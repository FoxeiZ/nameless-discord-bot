package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.filter.FloatPcmAudioFilter
import com.sedmelluq.discord.lavaplayer.format.StandardAudioDataFormats
import kotlinx.serialization.json.Json
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertFalse
import org.junit.jupiter.api.Assertions.assertNull
import org.junit.jupiter.api.Assertions.assertSame
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.nio.ByteBuffer
import java.nio.ShortBuffer

class AudioTapFilterTest {
    private class RecordingFilter : FloatPcmAudioFilter {
        var processCalls = 0
        var seekCalls = 0
        var flushCalls = 0
        var closeCalls = 0

        override fun process(input: Array<FloatArray>, offset: Int, length: Int) {
            processCalls += 1
        }

        override fun seekPerformed(requestedTime: Long, providedTime: Long) {
            seekCalls += 1
        }

        override fun flush() {
            flushCalls += 1
        }

        override fun close() {
            closeCalls += 1
        }
    }

    @Test
    fun `parseEnabledGuildId validates enabled boolean and snowflake string`() {
        val valid = Json.parseToJsonElement("""{"enabled": true, "guildId": "1457268148368838668"}""")
        assertEquals(1457268148368838668L, AudioTapExtension.parseEnabledGuildId(valid))

        val disabled = Json.parseToJsonElement("""{"enabled": false, "guildId": "1457268148368838668"}""")
        assertNull(AudioTapExtension.parseEnabledGuildId(disabled))

        val invalidGuild = Json.parseToJsonElement("""{"enabled": true, "guildId": "not-a-number"}""")
        assertNull(AudioTapExtension.parseEnabledGuildId(invalidGuild))

        val zeroGuild = Json.parseToJsonElement("""{"enabled": true, "guildId": "0"}""")
        assertNull(AudioTapExtension.parseEnabledGuildId(zeroGuild))
    }

    @Test
    fun `extension bypasses downstream output when disabled or unsupported sample rate`() {
        val config = RadioConfig()
        val relay = object : RelaySink {
            override fun sendOpus(guildId: Long, opusBytes: ByteArray) {}
            override fun sendReset(guildId: Long) {}
        }
        val extension = AudioTapExtension(config, relay, NoOpTapStateTracker)
        val downstream = RecordingFilter()

        val disabledJson = Json.parseToJsonElement("""{"enabled": false, "guildId": "123456"}""")
        assertFalse(extension.isEnabled(disabledJson))
        assertSame(downstream, extension.build(disabledJson, StandardAudioDataFormats.DISCORD_PCM_S16_BE, downstream))

        val enabledJson = Json.parseToJsonElement("""{"enabled": true, "guildId": "123456"}""")
        assertTrue(extension.isEnabled(enabledJson))
        // Common 44.1 kHz PCM must bypass safely rather than mis-encoding at 48 kHz
        val pcm44k = StandardAudioDataFormats.COMMON_PCM_S16_LE
        assertSame(downstream, extension.build(enabledJson, pcm44k, downstream))
    }

    @Test
    fun `filter isolates codec exceptions and still drives downstream output`() {
        val downstream = RecordingFilter()
        val resetGuilds = mutableListOf<Long>()
        val relay = object : RelaySink {
            override fun sendOpus(guildId: Long, opusBytes: ByteArray) {}
            override fun sendReset(guildId: Long) {
                resetGuilds.add(guildId)
            }
        }
        val throwingCodec = object : NativeOpusCodec {
            override fun encodeFrame(pcmInput: ShortBuffer, frameSamples: Int, opusOutput: ByteBuffer): Int {
                throw IllegalStateException("simulated native failure")
            }
        }
        var onCloseCalls = 0
        val encoder = OpusFrameEncoder(channelCount = 2, codec = throwingCodec) {}
        val filter = AudioTapFilter(
            guildId = 999L,
            output = downstream,
            encoder = encoder,
            relaySink = relay,
        ) {
            onCloseCalls += 1
        }

        val samples = arrayOf(FloatArray(960) { 0.1f }, FloatArray(960) { 0.1f })
        filter.process(samples, 0, 960)
        filter.seekPerformed(1000L, 1000L)
        filter.flush()
        filter.close()

        assertEquals(1, downstream.processCalls)
        assertEquals(1, downstream.seekCalls)
        assertEquals(1, downstream.flushCalls)
        assertEquals(1, downstream.closeCalls)
        assertEquals(1, onCloseCalls)
        assertEquals(listOf(999L, 999L), resetGuilds)
    }
}
