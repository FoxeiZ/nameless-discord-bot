package dev.foxeiz.lavaradio

import java.nio.ByteBuffer
import java.nio.ByteOrder

object PacketCodec {
    const val HEADER_BYTES = 9
    const val TYPE_OPUS: Byte = 0x01
    const val TYPE_RESET: Byte = 0x02

    fun encodeOpusPacket(guildId: Long, opusBytes: ByteArray): ByteArray {
        val frame = ByteArray(HEADER_BYTES + opusBytes.size)
        val buffer = ByteBuffer.wrap(frame).order(ByteOrder.BIG_ENDIAN)
        buffer.putLong(guildId)
        buffer.put(TYPE_OPUS)
        buffer.put(opusBytes)
        return frame
    }

    fun encodeReset(guildId: Long): ByteArray {
        val frame = ByteArray(HEADER_BYTES)
        val buffer = ByteBuffer.wrap(frame).order(ByteOrder.BIG_ENDIAN)
        buffer.putLong(guildId)
        buffer.put(TYPE_RESET)
        return frame
    }
}
