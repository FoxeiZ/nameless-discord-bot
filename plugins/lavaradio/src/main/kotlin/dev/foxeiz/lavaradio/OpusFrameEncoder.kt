package dev.foxeiz.lavaradio

import com.sedmelluq.discord.lavaplayer.natives.opus.OpusEncoder
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.ShortBuffer
import kotlin.math.roundToInt

fun interface OpusPacketSink {
    fun onPacket(opusBytes: ByteArray)
}

fun interface NativeOpusCodec : AutoCloseable {
    fun encodeFrame(pcmInput: ShortBuffer, frameSamples: Int, opusOutput: ByteBuffer): Int

    override fun close() {}
}

class LavaplayerOpusCodec(quality: Int) : NativeOpusCodec {
    private val encoder = OpusEncoder(OpusFrameEncoder.SAMPLE_RATE, OpusFrameEncoder.CHANNELS, quality)

    override fun encodeFrame(pcmInput: ShortBuffer, frameSamples: Int, opusOutput: ByteBuffer): Int =
        encoder.encode(pcmInput, frameSamples, opusOutput)

    override fun close() {
        encoder.close()
    }
}

class OpusFrameEncoder(
    private val channelCount: Int,
    private val codec: NativeOpusCodec,
    private val sink: OpusPacketSink,
) : AutoCloseable {
    // direct buffers are required by lavaplayer JNI OpusEncoder
    private val pcmByteBuffer: ByteBuffer = ByteBuffer
        .allocateDirect(FRAME_SAMPLES * CHANNELS * Short.SIZE_BYTES)
        .order(ByteOrder.nativeOrder())
    private val pcmShortBuffer: ShortBuffer = pcmByteBuffer.asShortBuffer()
    private val opusBuffer: ByteBuffer = ByteBuffer.allocateDirect(MAX_OPUS_BYTES)

    private var bufferedFrames = 0
    private var closed = false

    fun pushFloatPcm(input: Array<FloatArray>, offset: Int, length: Int) {
        if (closed || length <= 0 || input.isEmpty()) {
            return
        }

        val left = input[0]
        val right = if (channelCount > 1 && input.size > 1) input[1] else left
        val end = minOf(offset + length, left.size, right.size)

        for (index in offset until end) {
            pcmShortBuffer.put(floatToPcm16(left[index]))
            pcmShortBuffer.put(floatToPcm16(right[index]))
            bufferedFrames += 1

            if (bufferedFrames == FRAME_SAMPLES) {
                emitFullFrame()
            }
        }
    }

    fun reset() {
        bufferedFrames = 0
        pcmShortBuffer.clear()
    }

    override fun close() {
        if (closed) {
            return
        }
        closed = true
        reset()
        codec.close()
    }

    private fun emitFullFrame() {
        pcmShortBuffer.flip()
        opusBuffer.clear()
        val encodedLength = codec.encodeFrame(pcmShortBuffer, FRAME_SAMPLES, opusBuffer)
        if (encodedLength > 0) {
            val packet = ByteArray(encodedLength)
            opusBuffer.get(packet)
            sink.onPacket(packet)
        }
        bufferedFrames = 0
        pcmShortBuffer.clear()
    }

    companion object {
        const val SAMPLE_RATE = 48_000
        const val CHANNELS = 2
        const val FRAME_SAMPLES = 960
        const val MAX_OPUS_BYTES = 4000

        fun floatToPcm16(sample: Float): Short {
            val scaled = (sample.coerceIn(-1.0f, 1.0f) * 32767.0f).roundToInt()
            return scaled.coerceIn(Short.MIN_VALUE.toInt(), Short.MAX_VALUE.toInt()).toShort()
        }
    }
}
