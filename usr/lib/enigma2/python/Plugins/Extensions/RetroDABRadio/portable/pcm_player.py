# -*- coding: utf-8 -*-
"""Timestamped FAAD PCM output, without a second lossy encode."""
import sys
import struct

def wav_format(header):
    if len(header) != 44 or header[:4] != b"RIFF" or header[8:12] != b"WAVE" or header[36:40] != b"data":
        raise RuntimeError("Invalid FAAD WAV header")
    channels, rate = struct.unpack_from("<HI", header, 22)
    bits = struct.unpack_from("<H", header, 34)[0]
    if channels not in (1, 2) or bits != 16 or rate <= 0:
        raise RuntimeError("Unsupported FAAD PCM format")
    return channels, rate

def main():
    import gi
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    f = sys.stdin.buffer
    channels, rate = wav_format(f.read(44))
    pipeline = Gst.parse_launch(
        "appsrc name=src is-live=true format=time block=true max-bytes=192000 ! "
        "queue max-size-buffers=0 max-size-bytes=0 max-size-time=5000000000 min-threshold-time=1200000000 ! "
        "audioconvert ! audioresample ! audio/x-raw,format=S16LE,rate=48000,channels=2 ! "
        "dvbaudiosink name=sink sync=true async=false")
    src, sink = pipeline.get_by_name("src"), pipeline.get_by_name("sink")
    if sink.find_property("e2-sync"):
        sink.set_property("e2-sync", True)
    if sink.find_property("e2-async"):
        sink.set_property("e2-async", False)
    src.set_property("caps", Gst.Caps.from_string(
        "audio/x-raw,format=S16LE,layout=interleaved,rate=%d,channels=%d" % (rate, channels)))
    print("van HUNEN audio: TIMED PCM APPSRC", file=sys.stderr, flush=True)
    bus = pipeline.get_bus()
    pipeline.set_state(Gst.State.PLAYING)
    pts = 0
    chunk = max(1, rate // 50) * channels * 2
    try:
        while True:
            data = f.read(chunk)
            if not data:
                break
            data = data[:len(data) - len(data) % (channels * 2)]
            if not data:
                continue
            samples = len(data) // (channels * 2)
            duration = Gst.util_uint64_scale(samples, Gst.SECOND, rate)
            buf = Gst.Buffer.new_allocate(None, len(data), None)
            buf.fill(0, data)
            buf.pts = pts
            buf.dts = pts
            buf.duration = duration
            pts += duration
            result = src.emit("push-buffer", buf)
            if result != Gst.FlowReturn.OK:
                raise RuntimeError(str(result))
            while True:
                msg = bus.pop()
                if msg is None:
                    break
                if msg.type == Gst.MessageType.ERROR:
                    err, debug = msg.parse_error()
                    raise RuntimeError("%s (%s)" % (err, debug))
                if msg.type == Gst.MessageType.LATENCY:
                    pipeline.recalculate_latency()
    finally:
        pipeline.set_state(Gst.State.NULL)

if __name__ == "__main__":
    main()
