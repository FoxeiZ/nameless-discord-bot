package dev.foxeiz.lavaradio

import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Assertions.assertTrue
import org.junit.jupiter.api.Test
import java.nio.ByteBuffer
import java.nio.ShortBuffer

class OpusFrameEncoderTest {
    @Test
    fun `floatToPcm16 clamps out of range floats cleanly`() {
        assertEquals(Short.MAX_VALUE, OpusFrameEncoder.floatToPcm16(1.5f))
        assertEquals(Short.MAX_VALUE, OpusFrameEncoder.floatToPcm16(1.0f))
        assertEquals(0.toShort(), OpusFrameEncoder.floatToPcm16(0.0f))
        assertEquals((-32767).toShort(), OpusFrameEncoder.floatToPcm16(-1.0f))
        assertEquals((-32767).toShort(), OpusFrameEncoder.floatToPcm16(-2.5f))
    }

    @Test
    fun `pushFloatPcm accumulates irregular chunks into exact 960-sample Opus frames`() {
        val emitted = mutableListOf<ByteArray>()
        var capturedFirstFrame: ShortArray? = null
        var closed = false

        val fakeCodec = object : NativeOpusCodec {
            override fun encodeFrame(pcmInput: ShortBuffer, frameSamples: Int, opusOutput: ByteBuffer): Int {
                assertTrue(pcmInput.isDirect)
                assertTrue(opusOutput.isDirect)
                assertEquals(OpusFrameEncoder.FRAME_SAMPLES, frameSamples)
                if (capturedFirstFrame == null) {
                    val shorts = ShortArray(frameSamples * OpusFrameEncoder.CHANNELS)
                    pcmInput.get(shorts)
                    capturedFirstFrame = shorts
                }
                opusOutput.clear()
                opusOutput.put(byteArrayOf(0x11, 0x22, 0x33))
                opusOutput.flip()
                return 3
            }

            override fun close() {
                closed = true
            }
        }

        val encoder = OpusFrameEncoder(channelCount = 2, codec = fakeCodec) { packet ->
            emitted.add(packet)
        }

        val left400 = FloatArray(400) { 0.5f }
        val right400 = FloatArray(400) { -0.5f }
        encoder.pushFloatPcm(arrayOf(left400, right400), offset = 0, length = 400)
        assertEquals(0, emitted.size)

        val left600 = FloatArray(600) { 0.25f }
        val right600 = FloatArray(600) { -0.25f }
        encoder.pushFloatPcm(arrayOf(left600, right600), offset = 0, length = 600)
        assertEquals(1, emitted.size)
        assertArrayEquals(byteArrayOf(0x11, 0x22, 0x33), emitted[0])
        assertEquals(OpusFrameEncoder.floatToPcm16(0.5f), capturedFirstFrame!![0])
        assertEquals(OpusFrameEncoder.floatToPcm16(-0.5f), capturedFirstFrame!![1])

        // 40 leftover samples remain from previous push; 920 more completes frame 2
        val left920 = FloatArray(920) { 0.1f }
        val right920 = FloatArray(920) { 0.1f }
        encoder.pushFloatPcm(arrayOf(left920, right920), offset = 0, length = 920)
        assertEquals(2, emitted.size)

        encoder.close()
        assertTrue(closed)
    }

    @Test
    fun `reset discards partial tail and close stops encoding`() {
        val emitted = mutableListOf<ByteArray>()
        val fakeCodec = object : NativeOpusCodec {
            override fun encodeFrame(pcmInput: ShortBuffer, frameSamples: Int, opusOutput: ByteBuffer): Int {
                opusOutput.clear()
                opusOutput.put(byteArrayOf(0x01))
                opusOutput.flip()
                return 1
            }
        }
        val encoder = OpusFrameEncoder(channelCount = 1, codec = fakeCodec) { emitted.add(it) }

        val mono500 = FloatArray(500) { 0.2f }
        encoder.pushFloatPcm(arrayOf(mono500), offset = 0, length = 500)
        encoder.reset()

        val mono500Second = FloatArray(500) { 0.2f }
        encoder.pushFloatPcm(arrayOf(mono500Second), offset = 0, length = 500)
        assertEquals(0, emitted.size)

        val mono460 = FloatArray(460) { 0.2f }
        encoder.pushFloatPcm(arrayOf(mono460), offset = 0, length = 460)
        assertEquals(1, emitted.size)

        encoder.close()
        encoder.pushFloatPcm(arrayOf(FloatArray(960) { 0.2f }), offset = 0, length = 960)
        assertEquals(1, emitted.size)
    }
}
