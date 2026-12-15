package dev.foxeiz.lavaradio

import org.junit.jupiter.api.Assertions.assertArrayEquals
import org.junit.jupiter.api.Assertions.assertEquals
import org.junit.jupiter.api.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class PacketCodecTest {
    @Test
    fun `encodeOpusPacket writes 8-byte guild id, type 0x01, and payload`() {
        val guildId = 1457268148368838668L
        val opus = byteArrayOf(0xF8.toByte(), 0xFF.toByte(), 0xFE.toByte())

        val frame = PacketCodec.encodeOpusPacket(guildId, opus)
        assertEquals(PacketCodec.HEADER_BYTES + opus.size, frame.size)

        val buf = ByteBuffer.wrap(frame).order(ByteOrder.BIG_ENDIAN)
        assertEquals(guildId, buf.getLong())
        assertEquals(PacketCodec.TYPE_OPUS, buf.get())
        val actualOpus = ByteArray(opus.size)
        buf.get(actualOpus)
        assertArrayEquals(opus, actualOpus)
    }

    @Test
    fun `encodeReset writes 9-byte reset header`() {
        val guildId = 987654321012345678L
        val frame = PacketCodec.encodeReset(guildId)
        assertEquals(PacketCodec.HEADER_BYTES, frame.size)

        val buf = ByteBuffer.wrap(frame).order(ByteOrder.BIG_ENDIAN)
        assertEquals(guildId, buf.getLong())
        assertEquals(PacketCodec.TYPE_RESET, buf.get())
    }
}
