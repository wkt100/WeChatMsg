import math
import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from memotrace.core import voice  # noqa: E402

SILK = voice.SILK_HEADER + b'\x00' * 32


def sine_pcm(seconds=0.5, rate=voice.SAMPLE_RATE):
    n = int(seconds * rate)
    return b''.join(struct.pack('<h', int(8000 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(n))


class NormalizeTest(unittest.TestCase):
    def test_header_variants(self):
        self.assertEqual(voice.normalize_silk(b'\x02' + SILK), SILK)
        self.assertEqual(voice.normalize_silk(SILK), SILK)

    def test_rejects_non_silk(self):
        for bad in (b'', b'RIFF....', b'\x02garbage', b'<html>'):
            with self.assertRaises(voice.VoiceError):
                voice.normalize_silk(bad)


@unittest.skipIf(voice.find_ffmpeg() is None, '本机没有 ffmpeg')
class ConvertTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cache = Path(tmp.name) / 'cache'
        self.calls = 0

        def fake(silk, rate):
            self.calls += 1
            return sine_pcm()
        self.conv = voice.VoiceConverter(cache_dir=self.cache, decoder=fake)

    def test_converts_to_mp3_and_caches(self):
        mp3 = self.conv.to_mp3(b'\x02' + SILK)
        self.assertTrue(mp3.startswith(b'ID3') or mp3[:2] == b'\xff\xfb' or mp3[:2] == b'\xff\xf3')
        self.assertGreater(len(mp3), 1000)
        self.assertEqual(self.conv.to_mp3(SILK), mp3)  # 去掉前缀后内容相同，命中缓存
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(list(self.cache.glob('*.mp3'))), 1)
        self.assertEqual(list(self.cache.glob('*.part')), [])

    def test_decoder_failures_become_voice_errors(self):
        def boom(silk, rate):
            raise RuntimeError('x')
        with self.assertRaises(voice.VoiceError):
            voice.VoiceConverter(cache_dir=self.cache, decoder=boom).to_mp3(SILK)
        with self.assertRaises(voice.VoiceError):
            voice.VoiceConverter(cache_dir=self.cache, decoder=lambda s, r: b'').to_mp3(SILK)
        self.assertEqual(list(self.cache.glob('*.mp3')), [])

    def test_garbage_pcm_does_not_crash(self):
        try:
            voice.pcm_to_mp3(b'\x01', voice.find_ffmpeg())
        except voice.VoiceError:
            pass


def _has_pysilk():
    try:
        import pysilk  # noqa: F401
        return True
    except ImportError:
        return False


@unittest.skipIf(voice.find_ffmpeg() is None or not _has_pysilk(), '需要 ffmpeg 和 pysilk')
class RealSilkTest(unittest.TestCase):
    def test_real_silk_roundtrip_to_mp3(self):
        import pysilk
        silk = pysilk.encode(sine_pcm(1.0), 24000, sample_rate=24000)
        self.assertTrue(silk.startswith(b'\x02' + voice.SILK_HEADER))
        pcm = voice.pysilk_decoder()(silk, voice.SAMPLE_RATE)
        self.assertGreater(len(pcm), 10000)
        with tempfile.TemporaryDirectory() as d:
            conv = voice.VoiceConverter(cache_dir=d)
            mp3 = conv.to_mp3(silk)
            self.assertGreater(len(mp3), 1000)
            self.assertEqual(conv.to_mp3(silk[1:]), mp3)  # 去掉前缀的同一数据命中缓存
            self.assertTrue(mp3.startswith(b'ID3') or mp3[:2] in (b'\xff\xfb', b'\xff\xf3'))


class MissingDependencyTest(unittest.TestCase):
    def test_missing_ffmpeg(self):
        with tempfile.TemporaryDirectory() as d:
            conv = voice.VoiceConverter(cache_dir=d, decoder=lambda s, r: b'x')
            original = voice.find_ffmpeg
            voice.find_ffmpeg = lambda extra=None: None
            try:
                with self.assertRaises(voice.MissingDependency):
                    conv.to_mp3(SILK)
            finally:
                voice.find_ffmpeg = original

    def test_missing_pysilk_is_reported(self):
        try:
            import pysilk  # noqa: F401
            self.skipTest('本机已安装 pysilk')
        except ImportError:
            pass
        with self.assertRaises(voice.MissingDependency):
            voice.pysilk_decoder()


if __name__ == '__main__':
    unittest.main()
