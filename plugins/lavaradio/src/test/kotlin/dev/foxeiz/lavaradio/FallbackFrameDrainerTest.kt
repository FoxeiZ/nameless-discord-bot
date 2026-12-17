package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.filter.PcmFilterFactory
import com.sedmelluq.discord.lavaplayer.player.AudioPlayer
import com.sedmelluq.discord.lavaplayer.player.event.AudioEventListener
import com.sedmelluq.discord.lavaplayer.player.event.PlayerPauseEvent
import com.sedmelluq.discord.lavaplayer.player.event.PlayerResumeEvent
import com.sedmelluq.discord.lavaplayer.player.event.TrackEndEvent
import com.sedmelluq.discord.lavaplayer.player.event.TrackStartEvent
import com.sedmelluq.discord.lavaplayer.track.AudioTrack
import com.sedmelluq.discord.lavaplayer.track.AudioTrackEndReason
import com.sedmelluq.discord.lavaplayer.track.AudioTrackInfo
import com.sedmelluq.discord.lavaplayer.track.AudioTrackState
import com.sedmelluq.discord.lavaplayer.track.TrackMarker
import com.sedmelluq.discord.lavaplayer.track.playback.AudioFrame
import com.sedmelluq.discord.lavaplayer.track.playback.MutableAudioFrame
import dev.arbjerg.lavalink.api.IPlayer
import dev.arbjerg.lavalink.api.ISocketContext
import kotlinx.serialization.SerializationStrategy
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.Executors
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicLong

class FallbackFrameDrainerTest {
    private class StubTrack(initialPosMs: Long = 0L) : AudioTrack {
        private var posMs: Long = initialPosMs

        override fun getInfo(): AudioTrackInfo = AudioTrackInfo("Test", "Author", 60_000L, "id", false, null)
        override fun getIdentifier(): String = "id"
        override fun getState(): AudioTrackState = AudioTrackState.PLAYING
        override fun stop() {}
        override fun isSeekable(): Boolean = true
        override fun getPosition(): Long = posMs
        override fun setPosition(position: Long) {
            posMs = position
        }
        override fun setMarker(marker: TrackMarker?) {}
        override fun addMarker(marker: TrackMarker?) {}
        override fun removeMarker(marker: TrackMarker?) {}
        override fun getDuration(): Long = 60_000L
        override fun makeClone(): AudioTrack = StubTrack(posMs)
        override fun getSourceManager(): com.sedmelluq.discord.lavaplayer.source.AudioSourceManager? = null
        override fun setUserData(userData: Any?) {}
        override fun getUserData(): Any? = null
        override fun <T : Any?> getUserData(classification: Class<T>?): T? = null
    }

    private class StubAudioPlayer : AudioPlayer {
        private val listeners = CopyOnWriteArrayList<AudioEventListener>()
        var track: StubTrack? = null
        var pausedState: Boolean = false
        var drainCalls: Int = 0
        var provideReturnsFrame: Boolean = true

        override fun getPlayingTrack(): AudioTrack? = track
        override fun playTrack(track: AudioTrack) {
            startTrack(track, false)
        }

        override fun startTrack(track: AudioTrack?, noInterrupt: Boolean): Boolean {
            if (noInterrupt && this.track != null) {
                return false
            }
            val next = track as? StubTrack
            this.track = next
            if (next != null) {
                val evt = TrackStartEvent(this, next)
                listeners.forEach { it.onEvent(evt) }
            }
            return true
        }

        override fun stopTrack() {
            val prev = track ?: return
            track = null
            val evt = TrackEndEvent(this, prev, AudioTrackEndReason.STOPPED)
            listeners.forEach { it.onEvent(evt) }
        }

        override fun getVolume(): Int = 100
        override fun setVolume(volume: Int) {}
        override fun setFilterFactory(factory: PcmFilterFactory?) {}
        override fun setFrameBufferDuration(bufferDuration: Int?) {}
        override fun isPaused(): Boolean = pausedState
        override fun setPaused(value: Boolean) {
            pausedState = value
            val evt = if (value) PlayerPauseEvent(this) else PlayerResumeEvent(this)
            listeners.forEach { it.onEvent(evt) }
        }

        override fun destroy() {
            track = null
            listeners.clear()
        }

        override fun addListener(listener: AudioEventListener) {
            listeners.add(listener)
        }

        override fun removeListener(listener: AudioEventListener) {
            listeners.remove(listener)
        }

        override fun checkCleanup(threshold: Long) {}
        override fun provide(): AudioFrame? = null
        override fun provide(timeout: Long, unit: TimeUnit?): AudioFrame? = null
        override fun provide(targetFrame: MutableAudioFrame, timeout: Long, unit: TimeUnit?): Boolean = false

        override fun provide(targetFrame: MutableAudioFrame): Boolean {
            drainCalls += 1
            if (!provideReturnsFrame || pausedState) {
                return false
            }
            val active = track ?: return false
            val nextPos = active.position + 20L
            active.position = nextPos
            targetFrame.store(byteArrayOf(0x01, 0x02), 0, 2)
            targetFrame.timecode = nextPos
            return true
        }
    }

    private class StubSocketContext(private val playersMap: MutableMap<Long, IPlayer>) : ISocketContext {
        override val sessionId: String = "sess-1"
        override val userId: Long = 100L
        override val clientName: String = "test"
        override val players: Map<Long, IPlayer> get() = playersMap
        override fun getPlayer(guildId: Long): IPlayer = playersMap.getValue(guildId)
        override fun destroyPlayer(guildId: Long) {
            playersMap.remove(guildId)
        }
        override fun <T> sendMessage(serializer: SerializationStrategy<T>, message: T) {}
        override val state: ISocketContext.State = ISocketContext.State.OPEN
        override fun closeWebSocket() {}
        override fun closeWebSocket(closeCode: Int) {}
        override fun closeWebSocket(closeCode: Int, reason: String?) {}
    }

    private class StubPlayer(
        override val guildId: Long,
        override val audioPlayer: StubAudioPlayer,
        override val socketContext: ISocketContext,
    ) : IPlayer {
        override val track: AudioTrack? get() = audioPlayer.playingTrack
        override val isPlaying: Boolean get() = audioPlayer.playingTrack != null && !audioPlayer.isPaused
        override fun play(track: AudioTrack) = audioPlayer.playTrack(track)
        override fun stop() = audioPlayer.stopTrack()
        override fun setPause(pause: Boolean) {
            audioPlayer.isPaused = pause
        }
        override fun seekTo(position: Long) {}
        override fun setVolume(volume: Int) {}
    }

    @Test
    fun `drains frames after initial grace when external consumer is idle and yields to Koe`() {
        val nowNanos = AtomicLong(1_000_000_000L)
        val drainer = FallbackFrameDrainer(RadioConfig(), nowNanos::get, scheduler = null)
        val players = mutableMapOf<Long, IPlayer>()
        val context = StubSocketContext(players)
        val audioPlayer = StubAudioPlayer()
        val player = StubPlayer(guildId = 123L, audioPlayer = audioPlayer, socketContext = context)
        players[123L] = player

        drainer.onNewPlayer(context, player)
        val track = StubTrack(0L)
        audioPlayer.playTrack(track)
        val handle = drainer.registerTap(123L)

        // within the initial 120 ms grace window, no fallback drain runs
        drainer.tickOnce()
        assertEquals(0, audioPlayer.drainCalls)

        nowNanos.addAndGet(FallbackFrameDrainer.INITIAL_GRACE_NANOS)
        drainer.tickOnce()
        assertEquals(1, audioPlayer.drainCalls)
        assertEquals(20L, track.position)

        nowNanos.addAndGet(20_000_000L)
        drainer.tickOnce()
        assertEquals(2, audioPlayer.drainCalls)
        assertEquals(40L, track.position)

        // simulate Koe polling directly and advancing position ahead of drainer
        track.position = 60L
        nowNanos.addAndGet(20_000_000L)
        drainer.tickOnce()
        assertEquals(2, audioPlayer.drainCalls)

        // subsequent Koe advances keep drainer suppressed
        nowNanos.addAndGet(80_000_000L)
        track.position = 140L
        drainer.tickOnce()
        assertEquals(2, audioPlayer.drainCalls)

        // once Koe stops advancing for > EXTERNAL_SUPPRESS_NANOS, fallback resumes cleanly
        nowNanos.addAndGet(FallbackFrameDrainer.EXTERNAL_SUPPRESS_NANOS)
        drainer.tickOnce()
        assertEquals(3, audioPlayer.drainCalls)
        assertEquals(160L, track.position)

        handle.close()
        drainer.destroy()
    }

    @Test
    fun `scheduler pauses at zero wakeups on pause or tap close and survives overlapping filter rebuild`() {
        val nowNanos = AtomicLong(1_000_000_000L)
        val executor = Executors.newSingleThreadScheduledExecutor()
        val drainer = FallbackFrameDrainer(RadioConfig(), nowNanos::get, scheduler = executor)
        val players = mutableMapOf<Long, IPlayer>()
        val context = StubSocketContext(players)
        val audioPlayer = StubAudioPlayer()
        val player = StubPlayer(guildId = 456L, audioPlayer = audioPlayer, socketContext = context)
        players[456L] = player

        drainer.onNewPlayer(context, player)
        assertFalse(drainer.isScheduled())

        audioPlayer.isPaused = true
        audioPlayer.playTrack(StubTrack(0L))
        val firstHandle = drainer.registerTap(456L)
        assertFalse(drainer.isScheduled())

        // waking playback starts scheduler immediately
        audioPlayer.isPaused = false
        assertTrue(drainer.isScheduled())

        // filter rebuild registers new handle before old handle closes
        val secondHandle = drainer.registerTap(456L)
        firstHandle.close()
        assertTrue(drainer.isScheduled())

        // pausing cancels scheduled task back to idle
        audioPlayer.isPaused = true
        assertFalse(drainer.isScheduled())

        audioPlayer.isPaused = false
        assertTrue(drainer.isScheduled())
        assertFalse(drainer.isKeepaliveScheduled())
        secondHandle.close()
        assertFalse(drainer.isScheduled())

        drainer.destroy()
        assertFalse(drainer.isKeepaliveScheduled())
    }

    @Test
    fun `refreshes lavaplayer lastRequestTime via low-frequency paused keepalive without advancing position`() {
        val nowNanos = AtomicLong(1_000_000_000L)
        val executor = Executors.newSingleThreadScheduledExecutor()
        val drainer = FallbackFrameDrainer(RadioConfig(), nowNanos::get, scheduler = executor)
        val players = mutableMapOf<Long, IPlayer>()
        val context = StubSocketContext(players)
        val audioPlayer = StubAudioPlayer()
        val player = StubPlayer(guildId = 789L, audioPlayer = audioPlayer, socketContext = context)
        players[789L] = player

        drainer.onNewPlayer(context, player)
        val track = StubTrack(4_200L)
        audioPlayer.playTrack(track)
        audioPlayer.isPaused = true

        assertFalse(drainer.isScheduled())
        assertTrue(drainer.isKeepaliveScheduled())

        // tickOnce inside the 15s keepalive window does not call provide()
        nowNanos.addAndGet(5_000_000_000L)
        drainer.tickOnce()
        assertEquals(0, audioPlayer.drainCalls)

        // crossing PAUSED_KEEPALIVE_NANOS triggers keepalive provide() without advancing position
        nowNanos.addAndGet(FallbackFrameDrainer.PAUSED_KEEPALIVE_NANOS)
        drainer.tickOnce()
        assertEquals(1, audioPlayer.drainCalls)
        assertEquals(4_200L, track.position)

        // keepaliveOnce also invokes provide() directly while paused
        drainer.keepaliveOnce()
        assertEquals(2, audioPlayer.drainCalls)
        assertEquals(4_200L, track.position)

        // stopping or resuming stops the paused keepalive schedule cleanly
        audioPlayer.isPaused = false
        assertFalse(drainer.isKeepaliveScheduled())
        audioPlayer.isPaused = true
        assertTrue(drainer.isKeepaliveScheduled())
        audioPlayer.stopTrack()
        assertFalse(drainer.isKeepaliveScheduled())

        drainer.destroy()
    }

    @Test
    fun `configured filter drains failed pre-tap track when unpaused so LOAD_FAILED fires`() {
        val nowNanos = AtomicLong(1_000_000_000L)
        val executor = Executors.newSingleThreadScheduledExecutor()
        val drainer = FallbackFrameDrainer(RadioConfig(), nowNanos::get, scheduler = executor)
        val players = mutableMapOf<Long, IPlayer>()
        val context = StubSocketContext(players)
        val audioPlayer = StubAudioPlayer()
        val player = StubPlayer(guildId = 901L, audioPlayer = audioPlayer, socketContext = context)
        players[901L] = player

        drainer.onNewPlayer(context, player)
        drainer.setFilterConfigured(901L, true)
        audioPlayer.playTrack(StubTrack(0L))
        assertTrue(drainer.isScheduled())

        nowNanos.addAndGet(FallbackFrameDrainer.INITIAL_GRACE_NANOS)
        drainer.tickOnce()
        assertEquals(1, audioPlayer.drainCalls)

        drainer.setFilterConfigured(901L, false)
        assertFalse(drainer.isScheduled())
        drainer.destroy()
    }
}
