package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.player.AudioPlayer
import com.sedmelluq.discord.lavaplayer.player.event.AudioEventAdapter
import com.sedmelluq.discord.lavaplayer.track.AudioTrack
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame
import dev.arbjerg.lavalink.api.IPlayer
import dev.arbjerg.lavalink.api.ISocketContext
import dev.arbjerg.lavalink.api.PluginEventHandler
import org.slf4j.LoggerFactory
import org.springframework.beans.factory.DisposableBean
import org.springframework.beans.factory.annotation.Autowired
import org.springframework.stereotype.Service
import java.nio.ByteBuffer
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean

fun interface TapFilterHandle : AutoCloseable {
    override fun close()
}

interface TapStateTracker {
    fun registerTap(guildId: Long): TapFilterHandle
    fun setFilterConfigured(guildId: Long, enabled: Boolean) {}
}

object NoOpTapStateTracker : TapStateTracker {
    private val emptyHandle = TapFilterHandle {}

    override fun registerTap(guildId: Long): TapFilterHandle = emptyHandle
}

@Service
class FallbackFrameDrainer internal constructor(
    private val config: RadioConfig,
    private val clockNanos: () -> Long,
    private val scheduler: ScheduledExecutorService?,
) : PluginEventHandler(), TapStateTracker, DisposableBean {

    @Autowired
    constructor(config: RadioConfig) : this(
        config = config,
        clockNanos = System::nanoTime,
        scheduler = Executors.newSingleThreadScheduledExecutor { runnable ->
            Thread(runnable, "lavaradio-frame-drainer").apply { isDaemon = true }
        },
    )

    private val log = LoggerFactory.getLogger(FallbackFrameDrainer::class.java)
    private val players = ConcurrentHashMap<Long, PlayerSlot>()
    private val activeTaps = ConcurrentHashMap<Long, MutableSet<TapFilterHandle>>()
    private val configuredFilters = ConcurrentHashMap.newKeySet<Long>()
    private val running = AtomicBoolean(true)
    private val schedulerLock = Any()
    private val reusableBuffer: ByteBuffer = ByteBuffer.allocate(FRAME_BUFFER_BYTES)
    private val reusableFrame = MutableAudioFrame().apply { setBuffer(reusableBuffer) }

    private var scheduledTask: ScheduledFuture<*>? = null
    private var keepaliveTask: ScheduledFuture<*>? = null

    override fun registerTap(guildId: Long): TapFilterHandle {
        val handles = activeTaps.computeIfAbsent(guildId) { ConcurrentHashMap.newKeySet() }
        lateinit var handle: TapFilterHandle
        handle = TapFilterHandle {
            val remaining = activeTaps.computeIfPresent(guildId) { _, set ->
                set.remove(handle)
                set.takeIf { it.isNotEmpty() }
            }
            if (remaining == null) {
                reconcileSchedule()
            }
        }
        handles.add(handle)
        reconcileSchedule()
        return handle
    }

    override fun setFilterConfigured(guildId: Long, enabled: Boolean) {
        if (enabled) {
            configuredFilters.add(guildId)
        } else {
            configuredFilters.remove(guildId)
        }
        reconcileSchedule()
    }

    override fun onNewPlayer(context: ISocketContext, player: IPlayer) {
        val guildId = player.guildId
        val audioPlayer = player.audioPlayer
        val slot = PlayerSlot(guildId, audioPlayer)
        val listener = object : AudioEventAdapter() {
            override fun onTrackStart(player: AudioPlayer, track: AudioTrack) {
                slot.onTrackOrResume(track, clockNanos())
                reconcileSchedule()
            }

            override fun onPlayerResume(player: AudioPlayer) {
                slot.onTrackOrResume(player.playingTrack, clockNanos())
                reconcileSchedule()
            }

            override fun onPlayerPause(player: AudioPlayer) {
                slot.onPaused(clockNanos())
                reconcileSchedule()
            }

            override fun onTrackEnd(player: AudioPlayer, track: AudioTrack, endReason: AudioTrackEndReason) {
                slot.reset()
                reconcileSchedule()
            }
        }
        slot.listener = listener

        val previous = players.put(guildId, slot)
        previous?.let { oldSlot ->
            oldSlot.listener?.let { runCatching { oldSlot.audioPlayer.removeListener(it) } }
        }
        audioPlayer.addListener(listener)

        val activeTrack = audioPlayer.playingTrack
        if (activeTrack != null) {
            if (audioPlayer.isPaused) {
                slot.onPaused(clockNanos())
            } else {
                slot.onTrackOrResume(activeTrack, clockNanos())
            }
        }
        reconcileSchedule()
    }

    override fun onDestroyPlayer(context: ISocketContext, player: IPlayer) {
        val guildId = player.guildId
        val slot = players[guildId] ?: return
        if (slot.audioPlayer !== player.audioPlayer) {
            return
        }
        if (players.remove(guildId, slot)) {
            slot.listener?.let { runCatching { slot.audioPlayer.removeListener(it) } }
        }
        configuredFilters.remove(guildId)
        reconcileSchedule()
    }

    override fun onSocketContextDestroyed(context: ISocketContext) {
        for (player in context.players.values) {
            onDestroyPlayer(context, player)
        }
    }

    override fun destroy() {
        if (!running.compareAndSet(true, false)) {
            return
        }
        synchronized(schedulerLock) {
            scheduledTask?.cancel(false)
            scheduledTask = null
            keepaliveTask?.cancel(false)
            keepaliveTask = null
        }
        scheduler?.shutdownNow()
        players.values.forEach { slot ->
            slot.listener?.let { runCatching { slot.audioPlayer.removeListener(it) } }
        }
        players.clear()
        activeTaps.clear()
        configuredFilters.clear()
    }

    internal fun tickOnce() {
        if (!config.enabled || !running.get()) {
            return
        }
        val nowNanos = clockNanos()
        var anyEligible = false

        for ((guildId, slot) in players) {
            if (slot.audioPlayer.playingTrack != null && slot.audioPlayer.isPaused) {
                maybeRefreshPausedKeepalive(slot, nowNanos)
            }
            if (!shouldDrainGuild(guildId)) {
                slot.reset()
                continue
            }
            if (evaluateAndDrain(slot, nowNanos)) {
                anyEligible = true
            }
        }

        if (!anyEligible) {
            reconcileSchedule()
        }
    }

    internal fun keepaliveOnce() {
        if (!config.enabled || !running.get()) {
            return
        }
        val nowNanos = clockNanos()
        var anyPaused = false

        for (slot in players.values) {
            val audioPlayer = slot.audioPlayer
            if (audioPlayer.playingTrack != null && audioPlayer.isPaused) {
                anyPaused = true
                refreshPausedKeepalive(slot, nowNanos)
            }
        }

        if (!anyPaused) {
            reconcileSchedule()
        }
    }

    internal fun isScheduled(): Boolean = synchronized(schedulerLock) {
        scheduledTask?.let { !it.isCancelled && !it.isDone } ?: false
    }

    internal fun isKeepaliveScheduled(): Boolean = synchronized(schedulerLock) {
        keepaliveTask?.let { !it.isCancelled && !it.isDone } ?: false
    }

    private fun safeTick() {
        runCatching {
            tickOnce()
        }.onFailure { ex ->
            log.debug("lavaradio fallback drainer tick failed: {}", ex.message)
        }
    }

    private fun safeKeepalive() {
        runCatching {
            keepaliveOnce()
        }.onFailure { ex ->
            log.debug("lavaradio paused keepalive tick failed: {}", ex.message)
        }
    }

    private fun maybeRefreshPausedKeepalive(slot: PlayerSlot, nowNanos: Long) {
        val elapsed = synchronized(slot) {
            val last = slot.lastPausedKeepaliveNanos
            if (last == Long.MIN_VALUE) {
                slot.lastPausedKeepaliveNanos = nowNanos
                return
            }
            nowNanos - last
        }
        if (elapsed >= PAUSED_KEEPALIVE_NANOS) {
            refreshPausedKeepalive(slot, nowNanos)
        }
    }

    private fun refreshPausedKeepalive(slot: PlayerSlot, nowNanos: Long) {
        reusableBuffer.clear()
        runCatching {
            // calling provide() while paused updates lavaplayer lastRequestTime without decoding frames
            slot.audioPlayer.provide(reusableFrame)
        }.onFailure { ex ->
            log.debug("lavaradio paused keepalive failed for guild {}: {}", slot.guildId, ex.message)
        }
        synchronized(slot) {
            slot.lastPausedKeepaliveNanos = nowNanos
        }
    }

    private fun hasActiveTap(guildId: Long): Boolean =
        activeTaps[guildId]?.isNotEmpty() == true

    private fun shouldDrainGuild(guildId: Long): Boolean =
        hasActiveTap(guildId) || configuredFilters.contains(guildId)

    private fun evaluateAndDrain(slot: PlayerSlot, nowNanos: Long): Boolean {
        val audioPlayer = slot.audioPlayer
        val track = synchronized(slot) {
            val currentTrack = audioPlayer.playingTrack
            if (currentTrack == null || audioPlayer.isPaused) {
                slot.resetLocked()
                return false
            }

            if (currentTrack !== slot.trackedTrack) {
                slot.onTrackOrResumeLocked(currentTrack, nowNanos)
                return true
            }

            val currentPosMs = currentTrack.position
            if (currentPosMs != slot.lastDrainedPosMs) {
                // an external consumer (Koe) moved track position, so yield immediately
                slot.lastDrainedPosMs = currentPosMs
                slot.suppressUntilNanos = nowNanos + EXTERNAL_SUPPRESS_NANOS
                return true
            }

            if (nowNanos < slot.suppressUntilNanos) {
                return true
            }

            currentTrack
        }

        reusableBuffer.clear()
        val provided = runCatching {
            audioPlayer.provide(reusableFrame)
        }.onFailure { ex ->
            log.debug("lavaradio fallback provide failed for guild {}: {}", slot.guildId, ex.message)
        }.getOrDefault(false)

        if (provided) {
            synchronized(slot) {
                if (slot.trackedTrack === track) {
                    slot.lastDrainedPosMs = track.position
                }
            }
        }
        return true
    }

    private fun reconcileSchedule() {
        val exec = scheduler ?: return
        val canRun = running.get() && config.enabled
        val shouldDrain = canRun && players.entries.any { (guildId, slot) ->
            shouldDrainGuild(guildId) && slot.audioPlayer.playingTrack != null && !slot.audioPlayer.isPaused
        }
        val shouldKeepalive = canRun && players.values.any { slot ->
            slot.audioPlayer.playingTrack != null && slot.audioPlayer.isPaused
        }
        synchronized(schedulerLock) {
            val active = scheduledTask?.let { !it.isCancelled && !it.isDone } ?: false
            if (shouldDrain && !active && running.get()) {
                scheduledTask = exec.scheduleAtFixedRate(
                    ::safeTick,
                    TICK_INTERVAL_MS,
                    TICK_INTERVAL_MS,
                    TimeUnit.MILLISECONDS,
                )
            } else if (!shouldDrain && scheduledTask != null) {
                scheduledTask?.cancel(false)
                scheduledTask = null
            }

            val keepaliveActive = keepaliveTask?.let { !it.isCancelled && !it.isDone } ?: false
            if (shouldKeepalive && !keepaliveActive && running.get()) {
                keepaliveTask = exec.scheduleAtFixedRate(
                    ::safeKeepalive,
                    PAUSED_KEEPALIVE_INTERVAL_MS,
                    PAUSED_KEEPALIVE_INTERVAL_MS,
                    TimeUnit.MILLISECONDS,
                )
            } else if (!shouldKeepalive && keepaliveTask != null) {
                keepaliveTask?.cancel(false)
                keepaliveTask = null
            }
        }
    }

    private class PlayerSlot(
        val guildId: Long,
        val audioPlayer: AudioPlayer,
    ) {
        var listener: AudioEventAdapter? = null
        var trackedTrack: AudioTrack? = null
        var lastDrainedPosMs: Long = Long.MIN_VALUE
        var suppressUntilNanos: Long = 0L
        var lastPausedKeepaliveNanos: Long = Long.MIN_VALUE

        fun onTrackOrResume(track: AudioTrack?, nowNanos: Long) {
            synchronized(this) {
                onTrackOrResumeLocked(track, nowNanos)
            }
        }

        fun onPaused(nowNanos: Long) {
            synchronized(this) {
                resetLocked()
                lastPausedKeepaliveNanos = nowNanos
            }
        }

        fun reset() {
            synchronized(this) {
                resetLocked()
            }
        }

        fun onTrackOrResumeLocked(track: AudioTrack?, nowNanos: Long) {
            trackedTrack = track
            lastDrainedPosMs = track?.position ?: Long.MIN_VALUE
            suppressUntilNanos = nowNanos + INITIAL_GRACE_NANOS
            lastPausedKeepaliveNanos = Long.MIN_VALUE
        }

        fun resetLocked() {
            trackedTrack = null
            lastDrainedPosMs = Long.MIN_VALUE
            suppressUntilNanos = 0L
        }
    }

    companion object {
        private const val TICK_INTERVAL_MS = 20L
        private const val PAUSED_KEEPALIVE_INTERVAL_MS = 15_000L
        private const val FRAME_BUFFER_BYTES = 4096
        internal const val INITIAL_GRACE_NANOS = 120_000_000L
        internal const val EXTERNAL_SUPPRESS_NANOS = 160_000_000L
        internal const val PAUSED_KEEPALIVE_NANOS = 15_000_000_000L
    }
}
