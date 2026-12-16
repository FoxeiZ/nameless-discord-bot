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
    private val running = AtomicBoolean(true)
    private val schedulerLock = Any()
    private val reusableBuffer: ByteBuffer = ByteBuffer.allocate(FRAME_BUFFER_BYTES)
    private val reusableFrame = MutableAudioFrame().apply { setBuffer(reusableBuffer) }

    private var scheduledTask: ScheduledFuture<*>? = null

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
                slot.reset()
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

        if (audioPlayer.playingTrack != null && !audioPlayer.isPaused) {
            slot.onTrackOrResume(audioPlayer.playingTrack, clockNanos())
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
        }
        scheduler?.shutdownNow()
        players.values.forEach { slot ->
            slot.listener?.let { runCatching { slot.audioPlayer.removeListener(it) } }
        }
        players.clear()
        activeTaps.clear()
    }

    internal fun tickOnce() {
        if (!config.enabled || !running.get()) {
            return
        }
        val nowNanos = clockNanos()
        var anyEligible = false

        for ((guildId, slot) in players) {
            if (!hasActiveTap(guildId)) {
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

    internal fun isScheduled(): Boolean = synchronized(schedulerLock) {
        scheduledTask?.let { !it.isCancelled && !it.isDone } ?: false
    }

    private fun safeTick() {
        runCatching {
            tickOnce()
        }.onFailure { ex ->
            log.debug("lavaradio fallback drainer tick failed: {}", ex.message)
        }
    }

    private fun hasActiveTap(guildId: Long): Boolean =
        activeTaps[guildId]?.isNotEmpty() == true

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
        val shouldRun = running.get() && config.enabled && players.entries.any { (guildId, slot) ->
            hasActiveTap(guildId) && slot.audioPlayer.playingTrack != null && !slot.audioPlayer.isPaused
        }
        synchronized(schedulerLock) {
            val active = scheduledTask?.let { !it.isCancelled && !it.isDone } ?: false
            if (shouldRun && !active && running.get()) {
                scheduledTask = exec.scheduleAtFixedRate(
                    ::safeTick,
                    TICK_INTERVAL_MS,
                    TICK_INTERVAL_MS,
                    TimeUnit.MILLISECONDS,
                )
            } else if (!shouldRun && scheduledTask != null) {
                scheduledTask?.cancel(false)
                scheduledTask = null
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

        fun onTrackOrResume(track: AudioTrack?, nowNanos: Long) {
            synchronized(this) {
                onTrackOrResumeLocked(track, nowNanos)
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
        }

        fun resetLocked() {
            trackedTrack = null
            lastDrainedPosMs = Long.MIN_VALUE
            suppressUntilNanos = 0L
        }
    }

    companion object {
        private const val TICK_INTERVAL_MS = 20L
        private const val FRAME_BUFFER_BYTES = 4096
        internal const val INITIAL_GRACE_NANOS = 120_000_000L
        internal const val EXTERNAL_SUPPRESS_NANOS = 160_000_000L
    }
}
