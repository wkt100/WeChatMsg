'''语音：silk -> PCM -> mp3。silk 解码依赖 pysilk（可选），ffmpeg 用参数列表调用，不经过 shell。结果按键缓存到磁盘。'''
from __future__ import annotations

import hashlib
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Callable, Optional

SILK_HEADER = b'#!SILK_V3'
SAMPLE_RATE = 24000
FFMPEG_TIMEOUT = 30


class VoiceError(Exception):
    pass


class MissingDependency(VoiceError):
    pass


def normalize_silk(data: bytes) -> bytes:
    '''微信的 silk 数据常以 0x02 开头再接标准头；统一成以 #!SILK_V3 开头。'''
    if data.startswith(b'\x02' + SILK_HEADER):
        return data[1:]
    if data.startswith(SILK_HEADER):
        return data
    raise VoiceError('不是有效的 silk 数据')


def find_ffmpeg(extra: Optional[str] = None) -> Optional[str]:
    '''优先 PATH 中的 ffmpeg，其次调用方给出的备用路径。'''
    found = shutil.which('ffmpeg')
    if found:
        return found
    if extra and Path(extra).is_file():
        return str(extra)
    return None


def pysilk_decoder() -> Callable[[bytes, int], bytes]:
    try:
        import pysilk
    except ImportError as exc:
        raise MissingDependency('缺少语音解码依赖 pysilk（pip 包名 pysilk-mod）') from exc

    def decode(silk: bytes, rate: int) -> bytes:
        return pysilk.decode(silk, to_wav=False, sample_rate=rate)
    return decode


def pcm_to_mp3(pcm: bytes, ffmpeg: str, rate: int = SAMPLE_RATE) -> bytes:
    '''16 位小端单声道 PCM 经 stdin 送入 ffmpeg，mp3 从 stdout 读出。无需临时文件，参数全部是固定值。'''
    cmd = [ffmpeg, '-hide_banner', '-loglevel', 'error', '-f', 's16le', '-ar', str(rate), '-ac', '1',
           '-i', 'pipe:0', '-f', 'mp3', 'pipe:1']
    try:
        proc = subprocess.run(cmd, input=pcm, capture_output=True, timeout=FFMPEG_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise VoiceError('ffmpeg 转换超时') from exc
    except OSError as exc:
        raise VoiceError('无法运行 ffmpeg') from exc
    if proc.returncode != 0 or not proc.stdout:
        raise VoiceError('ffmpeg 转换失败')
    return proc.stdout


class VoiceConverter:
    def __init__(self, cache_dir=None, ffmpeg: Optional[str] = None,
                 decoder: Optional[Callable[[bytes, int], bytes]] = None):
        self.cache = Path(cache_dir) if cache_dir else Path(tempfile.gettempdir()) / 'memotrace_voice'
        self.ffmpeg = ffmpeg
        self.decoder = decoder

    def _key(self, silk: bytes) -> Path:
        return self.cache / (hashlib.sha256(silk).hexdigest() + '.mp3')

    def to_mp3(self, silk: bytes) -> bytes:
        silk = normalize_silk(silk)
        target = self._key(silk)
        if target.is_file():
            return target.read_bytes()
        ffmpeg = find_ffmpeg(self.ffmpeg)
        if ffmpeg is None:
            raise MissingDependency('缺少 ffmpeg')
        decoder = self.decoder or pysilk_decoder()
        try:
            pcm = decoder(b'\x02' + silk, SAMPLE_RATE)  # pysilk 只接受微信格式：\x02 + 标准头
        except VoiceError:
            raise
        except Exception as exc:
            raise VoiceError('silk 解码失败') from exc
        if not pcm:
            raise VoiceError('silk 解码结果为空')
        mp3 = pcm_to_mp3(pcm, ffmpeg)
        self.cache.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + '.part')
        tmp.write_bytes(mp3)
        tmp.replace(target)
        return mp3
