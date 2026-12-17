"""MP4 / fMP4 查看与等长编辑。画面和波形预览可选安装 PyAV（pip install av）。"""
import io
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Event
import re
import struct
import uuid
from collections import Counter, OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Optional
from urllib.parse import urlparse
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import requests


# 描述与解码分开。未知 box 仍显示位置、长度和原始数据。
BOX_INFO = {
    "ftyp": "文件类型 | 声明主品牌和兼容的文件格式。品牌不等同于实际音视频编码。",
    "styp": "分段类型 | 声明当前媒体段兼容的封装规范。",
    "moov": "电影元数据 | 描述全局时间轴和各条轨道。普通 MP4 的样本索引也在这里。",
    "mvhd": "电影头 | 定义电影时间轴。tkhd 的时长与 elst 的片段长度使用这个时基。",
    "trak": "轨道 | 一路视频、音频或字幕。通过 tkhd.track_ID 与分片关联。",
    "tkhd": "轨道头 | 描述轨道编号、启用状态、显示尺寸和变换矩阵。",
    "edts": "编辑信息 | 将轨道的媒体时间映射到电影的播放时间轴。",
    "elst": "编辑列表 | segment_duration 使用 mvhd 时基，media_time 使用 mdhd 时基。-1 表示空编辑。",
    "mdia": "媒体信息 | 汇集本轨道的时基、媒体类型和样本索引。",
    "mdhd": "媒体头 | 本轨道的时间单位和原始媒体时长。应用编辑列表后播放时长可能不同。",
    "hdlr": "处理器 | handler_type 标识当前媒体或元数据的类型。",
    "minf": "媒体细节 | 包含媒体专用头、数据来源和样本表。",
    "vmhd": "视频媒体头 | 指定视频合成模式及操作颜色。",
    "smhd": "声音媒体头 | balance 为左右声道平衡，0 表示居中。",
    "nmhd": "空媒体头 | 当前媒体类型无需额外的媒体头字段。",
    "dinf": "数据来源 | 指定本轨道的媒体数据存放在哪里。",
    "dref": "数据引用表 | 采样条目的 data_reference_index 从 1 开始引用这里的条目。",
    "url ": "数据地址 | flags 的最低位为 1 时，媒体数据在当前文件内。",
    "urn ": "资源名称 | 给出媒体数据的资源名和地址。",
    "stbl": "样本表 | 组合时间、大小、块映射和字节偏移即可定位单个样本。",
    "stsd": "样本描述表 | 每个条目给出编码类型、解码参数及数据引用。",
    "stts": "解码时间表 | 每项描述一组连续样本。累加 sample_delta 得到解码时间 DTS。",
    "ctts": "显示时间偏移表 | PTS = DTS + sample_offset。版本 1 允许负偏移。",
    "stss": "同步样本表 | 样本序号从 1 开始。普通 MP4 缺少此表时，所有样本均视为同步样本。",
    "stsc": "样本到块的映射 | 从 first_chunk 起，直到下一项起始块之前，使用相同的每块样本数。",
    "stco": "块偏移表 | 32 位块起始字节位置。块内样本位置由 stsz 或 stz2 累加得到。",
    "co64": "大文件块偏移表 | 64 位块起始字节位置，适用于超过 4 GiB 的偏移。",
    "stsz": "样本大小表 | sample_size 为 0 时逐样本记录大小，否则全轨使用固定大小。",
    "stz2": "紧凑样本大小表 | 每个样本使用 4、8 或 16 位记录大小。",
    "sdtp": "样本依赖关系 | 每个字节描述一个样本的依赖和冗余信息。",
    "sgpd": "样本组描述 | 定义分组属性，sbgp 用索引将样本映射到组。",
    "sbgp": "样本分组 | 记录连续样本所属的组，索引 0 表示没有对应组。",
    "mdat": "媒体数据 | 存放编码后的样本。下方按索引列出本区域的样本，选中一行查看该样本的字节。",
    "free": "预留空间 | 可供改写元数据时使用，不参与解码。",
    "skip": "填充空间 | 读取时可跳过的字节。",
    "wide": "扩展预留 | QuickTime 为后续大尺寸 box 预留的空间。",
    "udta": "用户数据 | 可包含标题、作者、编码工具等信息。",
    "meta": "元数据 | hdlr 指定元数据格式，ilst 可包含具体标签。",
    "ilst": "元数据列表 | 每个子项代表一种标签，实际值通常存储在 data 中。",
    "©nam": "标题 | 作品或文件的名称。", "©ART": "艺术家 | 作品的创作者。",
    "©too": "编码工具 | 写入文件所用的软件。", "©alb": "专辑 | 作品所属专辑。",
    "data": "标签值 | 数据类型决定如何解释后续内容。",
    "mvex": "电影扩展 | 提供后续分片可继承的轨道默认值。",
    "mehd": "分片总时长 | 使用电影时间轴的时间单位。",
    "trex": "轨道扩展 | 本轨道所有分片的默认值，tfhd 与 trun 可以覆盖它们。",
    "sidx": "分段索引 | 从本 box 末尾加 first_offset 定位引用，再累加各项 referenced_size。",
    "moof": "电影分片 | 本段的索引。mfhd 给出顺序，traf 给出各轨样本布局。",
    "mfhd": "分片头 | sequence_number 标识分片顺序，可用于排查丢段或乱序。",
    "traf": "轨道分片 | 通过 tfhd 标识轨道，tfdt 定位时间，trun 描述样本。",
    "tfhd": "轨道分片头 | 给出本段的基地址及默认样本属性。未指定的值继承对应的 trex。",
    "tfdt": "解码起点 | 本段首个样本的 DTS，使用当前轨道的 mdhd 时基。",
    "trun": "连续样本 | 样本属性优先取 trun，其次 tfhd、trex。PTS = DTS + 合成偏移。",
    "mfra": "分片随机访问索引 | 按轨道记录可定位的分片位置。",
    "tfra": "轨道随机访问 | 通过时间和 moof 偏移定位分片中的样本。",
    "mfro": "随机访问索引大小 | 从文件末尾反向定位 mfra。",
    "emsg": "定时事件 | 描述与媒体时间关联的事件及消息。",
    "avc1": "H.264 视频 | avcC 保存解码初始化参数。",
    "avc3": "H.264 视频 | 参数集也可随样本传输。",
    "hvc1": "H.265 视频 | hvcC 保存解码初始化参数。",
    "hev1": "H.265 视频 | 参数集也可随样本传输。",
    "av01": "AV1 视频 | av1C 保存解码配置。", "vp09": "VP9 视频 | vpcC 保存解码配置。",
    "mp4a": "MPEG 音频 | 声道和采样率还需结合 esds 中的解码配置判断。",
    "Opus": "Opus 音频 | dOps 给出预跳过量和流配置。",
    "avcC": "AVC 解码配置 | 给出 Profile、Level、NAL 长度字段宽度以及 SPS/PPS 参数集。",
    "hvcC": "HEVC 解码配置 | 给出档次、级别、位深、色度采样以及 VPS/SPS/PPS 参数集。",
    "fiel": "场顺序 | 描述每个样本包含的场数及排列方式。",
    "dOps": "Opus 配置 | 描述音频流的预跳过量、输入采样率和声道映射。",
    "iods": "初始对象描述 | 提供对象描述符和播放配置。",
    "ac-3": "AC-3 音频 | dac3 中给出 AC-3 比特流参数。",
    "ec-3": "E-AC-3 音频 | dec3 描述增强型 AC-3 子流。",
    "mp4v": "MPEG-4 视频 | 编码初始化信息见 esds。",
    "wvtt": "WebVTT 字幕 | vttC 存储字幕初始化配置。",
    "av1C": "AV1 解码配置 | 记录序列配置和位深。",
    "esds": "基本流描述 | ObjectTypeIndication 描述编码系列，具体音频类型见 AudioSpecificConfig。",
    "btrt": "码率信息 | 编码器给出的缓冲区大小和码率，0 可能表示未指定。",
    "pasp": "像素宽高比 | 像素宽高比乘以图像宽高比得到显示宽高比。",
    "colr": "色彩信息 | 描述色彩原色、传递函数、矩阵系数及量化范围。",
    "mdcv": "母版显示信息 | HDR 母版显示器的原色、白点、最小及最大亮度。",
    "clli": "内容亮度信息 | HDR 内容的最大像素亮度及最大帧平均亮度。",
    "encv": "加密视频 | frma 指示原始编码，schm、tenc 描述保护方式。",
    "enca": "加密音频 | frma 指示原始编码，schm、tenc 描述保护方式。",
    "sinf": "保护信息 | 汇集原始格式、保护方案和参数。",
    "frma": "原始格式 | 加密前的样本编码类型。",
    "schm": "保护方案 | scheme_type 标识采用的保护方式。",
    "schi": "保护方案参数 | 包含 tenc 等与方案相关的参数。",
    "tenc": "轨道加密配置 | 指示保护状态、默认 KID 和初始化向量长度。",
    "pssh": "保护系统头 | SystemID 标识保护系统，KID 标识关联的密钥。",
    "senc": "样本加密信息 | 记录初始化向量，可按子样本列出明文和加密区域大小。",
    "saio": "辅助信息偏移 | 指向辅助数据，如样本加密信息。",
    "saiz": "辅助信息大小 | 按样本记录辅助信息所占字节。",
    "uuid": "自定义扩展 | 由 16 字节的用户类型标识其格式。",
}

CONTAINERS = set("moov trak mdia minf stbl udta edts moof traf dinf mvex sinf schi mfra ilst wave".split())
FULL_BOXES = set((
    "mvhd tkhd mdhd hdlr vmhd smhd nmhd elst dref stsd stts ctts stss stsz stz2 "
    "stsc stco co64 sdtp sgpd sbgp mehd trex mfhd tfhd tfdt trun sidx tfra mfro "
    "emsg esds iods schm tenc pssh saiz saio senc"
).split()) | {"url ", "urn "}
VIDEO_ENTRIES = set("avc1 avc3 hvc1 hev1 encv av01 vp08 vp09 mp4v dvhe dvh1".split())
AUDIO_ENTRIES = set("mp4a enca ac-3 ec-3 ac-4 Opus fLaC alac".split())
PAGE_ROWS = 250
HEX_PAGE_SIZE = 4096


def fourcc(raw):
    return ''.join(chr(b) if b >= 32 else f"\\x{b:02x}" for b in raw)


def time_value(ticks, scale):
    if ticks is None:
        return "未知"
    if not scale:
        return f"{ticks} tick（时基未知）"
    return f"{ticks} tick  ({ticks / scale:.6f} s)"


def mp4_time(value):
    try:
        date = datetime(1904, 1, 1) + timedelta(seconds=value)
        return f"{value}  ({date:%Y-%m-%d %H:%M:%S} UTC)"
    except OverflowError:
        return f"{value}（日期越界）"


class Fields:
    """按大端顺序读取 box 的有效载荷。错误位置相对有效载荷起点。"""
    def __init__(self, data, pos=0):
        self.data = data
        self.pos = pos

    def take(self, n):
        end = self.pos + n
        if n < 0 or end > len(self.data):
            raise ValueError(f"偏移 +{self.pos} 需要 {n} B，仅剩 {len(self.data) - self.pos} B")
        value = self.data[self.pos:end]
        self.pos = end
        return value

    def unpack(self, fmt):
        spec = struct.Struct(">" + fmt)
        return spec.unpack(self.take(spec.size))

    def number(self, width=4, signed=False):
        return int.from_bytes(self.take(width), "big", signed=signed)

    def text(self):
        end = self.data.find(b'\x00', self.pos)
        if end < 0:
            raise ValueError(f"偏移 +{self.pos} 处的字符串缺少结束符")
        value = self.take(end - self.pos).decode("utf-8", "replace")
        self.pos += 1
        return value

    def rows(self, fmt, count):
        spec = struct.Struct(">" + fmt)
        return list(spec.iter_unpack(self.take(count * spec.size)))


def sample_flags(value):
    if value is None:
        return "未知"
    depends = ("未指定", "依赖其他样本", "独立解码", "保留值")[(value >> 24) & 3]
    sync = "非同步" if value & 0x10000 else "同步"
    return f"0x{value:08X} ({sync}, {depends})"


class NetStream:
    def __init__(self, url):
        self.url = url
        self.session = requests.Session()
        self.session.headers.update({
            'Accept-Encoding': 'identity',
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        })
        try:
            self.size = self.get_size()
        except (OSError, ValueError):
            self.session.close()
            raise
        self.position = 0
        self.buffer = b''
        self.chunk_size = 32768

    def get_size(self):
        try:
            with self.session.head(self.url, timeout=20, allow_redirects=True) as resp:
                if resp.ok and resp.headers.get("Content-Length"):
                    return int(resp.headers["Content-Length"])
        except (requests.RequestException, ValueError):
            pass
        # 一些服务只支持 GET。206 响应的 Content-Length 仅为本次返回的长度。
        with self.session.get(self.url, headers={"Range": "bytes=0-0"}, stream=True, timeout=20) as resp:
            resp.raise_for_status()
            match = re.search(r"/(\d+)$", resp.headers.get("Content-Range", ""))
            if match:
                return int(match.group(1))
            if resp.status_code == 200 and resp.headers.get("Content-Length"):
                return int(resp.headers["Content-Length"])
        raise OSError("无法取得文件总长度，请下载后打开。")

    def read(self, size=None):
        available = self.size - self.position
        size = available if size is None or size < 0 else min(size, available)
        result = bytearray()
        while len(result) < size:
            if not self.buffer:
                start = self.position
                end = min(self.size, start + max(self.chunk_size, size - len(result)))
                headers = {'Range': f'bytes={start}-{end-1}'}
                with self.session.get(self.url, headers=headers, stream=True, timeout=20) as resp:
                    resp.raise_for_status()
                    if resp.status_code == 206:
                        if not resp.headers.get("Content-Range", "").startswith(f"bytes {start}-"):
                            raise OSError("HTTP 返回的字节范围与请求不一致")
                        self.buffer = resp.raw.read(end - start)
                    elif start == 0:
                        self.buffer = resp.raw.read(end)
                    else:
                        raise OSError("服务器不支持 HTTP Range，无法随机读取，请下载后打开")
                if not self.buffer:
                    raise OSError(f"网络流在字节 {start} 提前结束")
            n = min(size - len(result), len(self.buffer))
            result.extend(self.buffer[:n])
            self.buffer = self.buffer[n:]
            self.position += n
        return bytes(result)

    def seek(self, offset, whence=io.SEEK_SET):
        if whence == io.SEEK_CUR:
            offset += self.position
        elif whence == io.SEEK_END:
            offset += self.size
        offset = max(0, min(offset, self.size))
        advance = offset - self.position
        self.buffer = self.buffer[advance:] if 0 <= advance <= len(self.buffer) else b''
        self.position = offset
        return offset


class BitReader:
    def __init__(self, data):
        self.data = data
        self.ptr = 0
        self.bit_pos = 0

    def read_bit(self):
        if self.ptr >= len(self.data):
            raise ValueError("位流提前结束")

        bit = (self.data[self.ptr] >> (7 - self.bit_pos)) & 1
        self.bit_pos += 1
        if self.bit_pos >= 8:
            self.bit_pos = 0
            self.ptr += 1
        return bit

    def read_bits(self, n):
        val = 0
        for _ in range(n):
            val = (val << 1) | self.read_bit()
        return val

    def read_ue(self):
        leading_zeros = 0
        while self.read_bit() == 0:
            leading_zeros += 1
            if leading_zeros > 31:
                raise ValueError("无效的 Exp-Golomb 码")
        if leading_zeros == 0:
            return 0
        return (1 << leading_zeros) - 1 + self.read_bits(leading_zeros)

    def read_se(self):
        ue = self.read_ue()
        return (ue + 1) // 2 if (ue % 2) else -(ue // 2)


@dataclass
class FrameInfo:
    index: int
    track_id: int
    dts: Optional[int]
    pts: Optional[int]
    duration: Optional[int]
    offset: Optional[int]
    size: Optional[int]
    flags: str
    timescale: int

    def describe(self):
        def timestamp(value):
            if value is None:
                return "?"
            return f"{value / self.timescale:.6f}s" if self.timescale else f"{value}tick"

        return (f"Track {self.track_id}  #{self.index}  PTS {timestamp(self.pts)}  "
                f"DTS {timestamp(self.dts)}  duration {timestamp(self.duration)}  "
                f"offset {self.offset if self.offset is not None else '?'}  "
                f"size {self.size if self.size is not None else '?'} B  {self.flags}")


class TRACK:
    def __init__(self):
        self.timescale = 0
        self.handler_type = 'unknown'
        self.codec_type = "unknown"
        self.elst = []
        self.stts = []
        self.ctts = []
        self.stsz = []
        self.stsc = []
        self.stco = []
        self.stss = None
        self.trackID = 0
        self.nal_size = 4
        self.iv_size = None
        self.encrypted = False
        self.defaults = {}
        self.cumulativeTime = 0

    def calculate_frame_info(self, stream):
        total = len(self.stsz)
        if not total:
            return []
        if sum(n for n, _ in self.stts) != total:
            raise ValueError("stts 样本数与大小表不一致")
        if self.ctts and sum(n for n, _ in self.ctts) != total:
            raise ValueError("ctts 样本数与大小表不一致")
        if not self.stsc or self.stsc[0][0] != 1:
            raise ValueError("缺少从第 1 块开始的 stsc 映射")
        durations = (d for n, d in self.stts for _ in range(n))
        offsets = (d for n, d in self.ctts for _ in range(n))
        sync = set(self.stss) if self.stss is not None else None
        dts = 0
        frames = []
        for i, (first, count, _) in enumerate(self.stsc):
            stop = self.stsc[i + 1][0] if i + 1 < len(self.stsc) else len(self.stco) + 1
            if stop <= first or stop > len(self.stco) + 1 or not count:
                raise ValueError("stsc 引用了无效的块范围")
            for chunk in range(first - 1, stop - 1):
                pos = self.stco[chunk]
                for _ in range(count):
                    index = len(frames)
                    if index >= total:
                        raise ValueError("块中样本数超过大小表记录")
                    size = self.stsz[index]
                    duration = next(durations)
                    pts = dts + next(offsets, 0)
                    flag = self.handler_type
                    if self.handler_type == 'vide':
                        flag = '同步' if sync is None or index + 1 in sync else '非同步'
                        if self.codec_type == "avcc" and stream is not None and not self.encrypted:
                            flag = self.getFrameType(stream, pos, size) or flag
                    frames.append(FrameInfo(index + 1, self.trackID, dts, pts, duration,
                                            pos, size, flag, self.timescale))
                    pos += size
                    dts += duration
        if len(frames) != total:
            raise ValueError("块中样本数少于大小表记录")
        return sorted(frames, key=lambda f: f.pts)

    def getFrameType(self, file, offset, size):
        # 只在当前样本范围内找首个 VCL NAL。损坏的长度不能越过样本。
        end = offset + size
        while offset + self.nal_size < end:
            file.seek(offset)
            length = int.from_bytes(file.read(self.nal_size), "big")
            offset += self.nal_size
            if not length or offset + length > end:
                return None
            data = file.read(min(length, 32))
            if not data:
                return None
            kind = data[0] & 31
            if kind == 5:
                return "IDR"
            if kind == 1:
                try:
                    reader = BitReader(data[1:])
                    reader.read_ue()
                    return ("P", "B", "I", "SP", "SI")[reader.read_ue() % 5]
                except ValueError:
                    return None
            offset += length


@dataclass(frozen=True)
class ByteChange:
    offset: int
    data: bytes


def overlay(data, start, changes):
    """按操作顺序应用重叠的等长修改，只复制与当前读取范围相交的字节。"""
    result = None
    for change in changes:
        left = max(change.offset, start)
        right = min(change.offset + len(change.data), start + len(data))
        if left < right:
            if result is None:
                result = bytearray(data)
            result[left-start:right-start] = change.data[left-change.offset:right-change.offset]
    return bytes(result) if result is not None else data


def file_stamp(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


class MediaReader:
    """预览和导出各用独立的只读流，避免与主界面争用文件游标。"""
    def __init__(self, source, stamp, changes, stop=None):
        self.changes = changes
        self.stop = stop
        self.stamp = stamp
        self.stream = NetStream(source) if stamp is None else open(source, "rb")
        if stamp is not None and file_stamp(os.fstat(self.stream.fileno())) != stamp:
            self.stream.close()
            raise OSError("源文件已改变，请重新打开。")

    def tell(self):
        return self.stream.position if self.stamp is None else self.stream.tell()

    def seek(self, offset, whence=0):
        return self.stream.seek(offset, whence)

    def read(self, count=-1):
        if self.stop is not None and self.stop.is_set():
            return b""
        start = self.tell()
        return overlay(self.stream.read(count), start, self.changes)

    def close(self):
        if self.stamp is None:
            self.stream.session.close()
        else:
            self.stream.close()


def save_media(source, stamp, changes, size, destination):
    if stamp is not None and os.path.exists(destination) and os.path.samefile(source, destination):
        raise ValueError("请选择不同的输出文件，保留原文件。")
    folder = os.path.dirname(os.path.abspath(destination))
    temp_path = None
    try:
        with closing(MediaReader(source, stamp, changes)) as reader:
            with tempfile.NamedTemporaryFile(dir=folder, prefix=".mdat-", delete=False) as out:
                temp_path = out.name
                remaining = size
                while remaining:
                    chunk = reader.read(min(remaining, 4 * 1024 * 1024))
                    if not chunk:
                        raise OSError("源文件提前结束，已取消保存。")
                    out.write(chunk)
                    remaining -= len(chunk)
                if reader.read(1) or (stamp is not None and file_stamp(os.stat(source)) != stamp):
                    raise OSError("读取期间源文件发生变化，已取消保存。")
                out.flush()
                os.fsync(out.fileno())
        os.replace(temp_path, destination)
        temp_path = None
    finally:
        if temp_path is not None:
            os.unlink(temp_path)


def frame_pixels(av, frame, width, height):
    if isinstance(frame, av.AudioFrame):
        mono = av.AudioResampler(format="s16", layout="mono", rate=frame.sample_rate).resample(frame)
        if not mono:
            raise ValueError("没有可显示的音频样本。")
        pcm = mono[0]
        samples = struct.unpack_from(f"={pcm.samples}h", pcm.planes[0])
        return "audio", f"音频波形 · {frame.sample_rate} Hz · {frame.layout.name} · {frame.samples} 个采样", samples
    ratio = min(width / frame.width, height / frame.height)
    w, h = max(1, int(frame.width * ratio)), max(1, int(frame.height * ratio))
    image = frame.reformat(width=w, height=h, format="rgb24")
    plane = image.planes[0]
    stride = plane.line_size
    # RGB 平面有行对齐填充，Tk 的 PPM 数据必须紧密排列。
    raw = memoryview(plane)
    pixels = b"".join(raw[i*stride:i*stride + w*3] for i in range(h))
    ppm = f"P6\n{w} {h}\n255\n".encode("ascii") + pixels
    return "video", f"视频画面 · {frame.width} × {frame.height} · {frame.format.name}", ppm


def decode_frames(source, stamp, changes, frame, width, height, stop):
    """定位目标样本，之后按显示顺序继续输出，调用方用 send 传入本次取消信号。"""
    try:
        import av
    except ImportError as error:
        raise RuntimeError("画面和波形需要 PyAV，请运行 python -m pip install av 后重新打开。") from error
    # 先从目标前的关键帧开始。若容器索引让 seek 越过目标，再从头确认。
    seconds = Fraction(frame.dts, frame.timescale) if frame.dts and frame.timescale else 0
    for try_seek in (True, False):
        if stop.is_set():
            return None
        with closing(MediaReader(source, stamp, changes, stop)) as reader:
            with av.open(reader, format="mov", options={"ignore_editlist": "1"}) as movie:
                stream = next((s for s in movie.streams if s.id == frame.track_id), None)
                if stream is None or stream.type not in ("audio", "video"):
                    raise ValueError("找不到对应的音视频轨道。独立分片请与初始化段一起打开。")
                # 视频直接回退到目标 DTS 前的关键帧，音频保留一秒预解码。
                start = seconds if stream.type == "video" else seconds - 1
                seek = try_seek and start > 0
                if seek:
                    try:
                        movie.seek(int(start / stream.time_base), stream=stream, backward=True)
                    except (ValueError, OSError):
                        continue
                codec = stream.codec_context
                if codec is None:
                    raise ValueError("此编码没有可用的解码器。")
                if stream.type == "video":
                    codec.thread_count = min(8, os.cpu_count() or 1)
                    codec.thread_type = "AUTO"
                # 利用解码器传递源 packet 的文件位置，B 帧重排后仍能精确匹配。
                use_opaque = hasattr(codec, "copy_opaque")
                if use_opaque:
                    codec.copy_opaque = True
                target_pts = None
                found = matched = False
                for packet in movie.demux(stream):
                    if stop.is_set():
                        return None
                    if packet.pos == frame.offset:
                        target_pts = packet.pts
                        found = True
                    if use_opaque and packet.pos is not None:
                        packet.opaque = packet.pos
                    for decoded in packet.decode():
                        if stop.is_set():
                            return None
                        origin = getattr(decoded, "opaque", None)
                        if not matched:
                            matched = (origin == frame.offset if origin is not None else
                                       target_pts is not None and decoded.pts == target_pts)
                            if not matched:
                                continue
                        if decoded.is_corrupt:
                            raise ValueError("解码器报告帧已损坏，请检查样本字节。")
                        stop = yield origin, frame_pixels(av, decoded, width, height)
                        reader.stop = stop
                    if seek and not found and packet.pos is not None and packet.pos > frame.offset:
                        break
                if matched:
                    return
                if not seek:
                    break
    raise ValueError("未能匹配该样本的解码输出，仍可在 Hex 页查看原始内容。")


class PreviewDecoder:
    """单个预览线程独占解码器，连续切帧时复用解码进度。"""
    MAX_ADVANCE = 8

    def __init__(self, source, stamp):
        self.source, self.stamp = source, stamp
        self.frames = self.last = None
        self.cache = OrderedDict()
        self.changes = self.size = None

    def close(self):
        self.close_frames()
        self.cache.clear()
        self.changes = self.size = None

    def close_frames(self):
        if self.frames is not None:
            self.frames.close()
            self.frames = self.last = None

    def decode(self, changes, frame, width, height, stop):
        if stop.is_set():
            return
        if self.stamp is not None and file_stamp(os.stat(self.source)) != self.stamp:
            self.close()
            raise OSError("源文件已改变，请重新打开。")
        if self.changes is not changes or self.size != (width, height):
            self.close()
            self.changes, self.size = changes, (width, height)

        key = (frame.track_id, frame.offset)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]

        # B 帧的文件位置与显示顺序可能不同，按 PTS 判断方向，按源位置确认命中。
        last = self.last
        if (last and last.track_id == frame.track_id and last.duration and
                last.pts is not None and frame.pts is not None and
                0 < frame.pts - last.pts <= self.MAX_ADVANCE * last.duration):
            for _ in range(self.MAX_ADVANCE):
                try:
                    offset, preview = self.frames.send(stop)
                except (StopIteration, ValueError, OSError):
                    break
                if offset is None or stop.is_set():
                    break
                self.remember(frame.track_id, offset, preview)
                if offset == frame.offset:
                    self.last = frame
                    return preview

        self.close_frames()
        if stop.is_set():
            return
        self.frames = decode_frames(self.source, self.stamp, changes, frame, width, height, stop)
        result = next(self.frames, None)
        if result is None:
            self.close_frames()
            return
        offset, preview = result
        if self.stamp is not None and preview[0] == "video":
            self.remember(frame.track_id, frame.offset, preview)
            if offset is not None:
                self.last = frame
                return preview
        self.close_frames()
        return preview

    def remember(self, track_id, offset, preview):
        # 缓存的是缩放后的 RGB 数据，最多 16 帧、约 24 MiB。
        limit = min(16, (24 * 1024 * 1024) // (3 * self.size[0] * self.size[1]))
        self.cache[track_id, offset] = preview
        self.cache.move_to_end((track_id, offset))
        while len(self.cache) > limit:
            self.cache.popitem(last=False)


class HexEditDialog(simpledialog.Dialog):
    """仅替换当前样本或 mdat 有效载荷中的连续字节。"""
    def __init__(self, parent, bounds, start, length, read_bytes):
        self.low, self.high = bounds
        self.read_bytes = read_bytes
        self.start = start
        self.length = length
        self.loaded = None
        super().__init__(parent, "等长修改 mdat")

    def body(self, master):
        ttk.Label(master, text=f"有效文件范围  [0x{self.low:X}, 0x{self.high:X})    "
                              "偏移支持十进制和 0x 十六进制").pack(anchor="w")
        bar = ttk.Frame(master)
        bar.pack(fill=tk.X, pady=6)
        ttk.Label(bar, text="文件偏移").pack(side=tk.LEFT)
        self.offset = ttk.Entry(bar, width=18)
        self.offset.pack(side=tk.LEFT, padx=5)
        self.offset.insert(0, f"0x{self.start:X}")
        ttk.Label(bar, text="长度 (B)").pack(side=tk.LEFT)
        self.count = ttk.Entry(bar, width=9)
        self.count.pack(side=tk.LEFT, padx=5)
        self.count.insert(0, str(self.length))
        ttk.Button(bar, text="读取范围", command=self.load).pack(side=tk.LEFT)
        self.text = tk.Text(master, font=("Courier", 11), height=15, width=54, undo=True, wrap="none")
        scroll = ttk.Scrollbar(master, command=self.text.yview)
        self.text.config(yscrollcommand=scroll.set)
        ttk.Label(master, text="仅替换等量字节。修改压缩数据可能导致无法解码，请保留原文件。").pack(side=tk.BOTTOM)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.text.pack(fill=tk.BOTH, expand=True)
        self.load()
        return self.text

    def interval(self):
        raw = self.offset.get().strip()
        start = int(raw, 16 if raw.lower().startswith("0x") else 10)
        length = int(self.count.get())
        if not self.low <= start < start + length <= self.high:
            raise ValueError("所选范围必须完整位于当前样本或 mdat 有效载荷内。")
        if length > 1024 * 1024:
            raise ValueError("单次编辑最多 1 MiB，较大的区域可以分段修改。")
        return start, length

    def load(self):
        try:
            start, length = self.interval()
            data = self.read_bytes(start, length)
        except (OSError, ValueError) as error:
            messagebox.showerror("读取失败", str(error), parent=self)
            return
        self.loaded = start, length
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", "\n".join(data[i:i+16].hex(" ").upper() for i in range(0, length, 16)))
        self.text.edit_reset()
        self.text.mark_set("insert", "1.0")
        self.text.see("1.0")

    def validate(self):
        try:
            start, length = self.interval()
            if self.loaded != (start, length):
                raise ValueError("偏移或长度已改变，请先点“读取范围”。")
            value = self.text.get("1.0", "end-1c")
            if re.search(r"[^0-9a-fA-F\s]", value):
                raise ValueError("仅允许输入十六进制数字和空白。")
            digits = "".join(value.split())
            if len(digits) != length * 2:
                raise ValueError(f"需要 {length} B，即 {length * 2} 个十六进制数字，当前为 {len(digits)} 个。")
            self.result = start, bytes.fromhex(digits)
            return True
        except ValueError as error:
            messagebox.showerror("修改无效", str(error), parent=self)
            return False

    def buttonbox(self):
        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, padx=8, pady=8)
        ttk.Button(bar, text="取消", command=self.cancel).pack(side=tk.RIGHT)
        ttk.Button(bar, text="应用修改", command=self.ok).pack(side=tk.RIGHT, padx=5)
        self.bind("<Escape>", self.cancel)
        self.bind("<Control-Return>", self.ok)


class PreviewText(tk.Text):
    """按固定行数预留空间，长文本在控件内换行、滚动。"""
    def __init__(self, parent, lines, font="TkDefaultFont"):
        style = ttk.Style(parent)
        super().__init__(parent, height=lines, width=1, wrap=tk.WORD, font=font,
                         bg=style.lookup("TFrame", "background") or parent.winfo_toplevel()["bg"],
                         fg=style.lookup("TLabel", "foreground") or "black",
                         borderwidth=0, highlightthickness=0, padx=0, pady=0,
                         state=tk.DISABLED, exportselection=False)

    def set(self, text):
        self.config(state=tk.NORMAL)
        self.replace("1.0", tk.END, text)
        self.yview_moveto(0)
        self.config(state=tk.DISABLED)


class MP4ParserApp:

    def __init__(self, root, source):
        self.root = root
        self.root.title("MP4 Box Parser")

        self.source = source
        self.is_network_stream = urlparse(source).scheme in ("http", "https")
        self.stream = None
        self.box_descriptions = {}
        self.box_ranges = {}
        self.entry_counts = {}
        self.asked_timescale = set()
        self.tables = {}
        self.timescale = 0
        self.duration = 0
        self.tracks = []
        self.currentTrak = None
        self.moof_startPos = 0
        self.next_data = None
        self.frame_info_list = []
        self.media_frames = None
        self.truns = {}
        self.selected_item = None
        self.page = 0
        self.stamp = None
        self.mdat_ranges = {}
        self.changes = self.saved_changes = ()
        self.saving = False
        self.active_frame = None
        self.preview_stop = self.preview_timer = None
        self.preview_photo = self.preview_audio = self.preview_scaled = None
        self.save_jobs = ThreadPoolExecutor(max_workers=1)
        self.preview_jobs = ThreadPoolExecutor(max_workers=1)

        # main frame
        self.main_frame = tk.Frame(self.root)
        self.main_frame.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        self.file_label = tk.Label(self.main_frame, text=source, font=("Arial", 12, "bold"))
        self.file_label.pack(anchor="w")

        vertical_pane = tk.PanedWindow(self.main_frame, orient=tk.VERTICAL)
        vertical_pane.pack(fill=tk.BOTH, expand=True)
        # 左侧 Treeview 组件
        tree_frame = tk.Frame(vertical_pane)

        self.tree = ttk.Treeview(tree_frame, columns=("Type",  "Start Address", "Size"))
        self.tree.heading("#0", text="Box · 用途", anchor="w")
        self.tree.heading("Type", text="FourCC", anchor="w")
        self.tree.heading("Size", text="大小 (B)", anchor="w")
        self.tree.heading("Start Address", text="文件偏移 (B)", anchor="w")

        self.tree.column("#0", width=320)
        self.tree.column("Type", width=100)
        self.tree.column("Size", width=100)
        self.tree.column("Start Address", width=150)

        tree_scroll = ttk.Scrollbar(tree_frame, orient=tk.VERTICAL, command=self.tree.yview)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.config(yscrollcommand=tree_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self.tree.bind("<<TreeviewSelect>>", self.on_tree_select)
        vertical_pane.add(tree_frame)

        bottom_pane = tk.PanedWindow(vertical_pane, orient=tk.HORIZONTAL)

        box_description_frame = tk.Frame(bottom_pane)
        toolbar = ttk.Frame(box_description_frame)
        toolbar.pack(fill=tk.X)
        self.description_label = ttk.Label(toolbar, text="Box 详情")
        self.description_label.pack(side=tk.LEFT)
        ttk.Button(toolbar, text="复制本页", width=9, command=self.copy_page).pack(side=tk.RIGHT)
        self.next_page = ttk.Button(toolbar, text="下一页", width=8, state="disabled",
                                    command=lambda: self.show_page(self.page + 1))
        self.prev_page = ttk.Button(toolbar, text="上一页", width=8, state="disabled",
                                    command=lambda: self.show_page(self.page - 1))
        self.next_page.pack(side=tk.RIGHT)
        self.prev_page.pack(side=tk.RIGHT)
        desc_scroll_x = ttk.Scrollbar(box_description_frame, orient=tk.HORIZONTAL)
        desc_scroll_x.pack(side=tk.BOTTOM, fill=tk.X)

        desc_scroll_y = tk.Scrollbar(box_description_frame, orient=tk.VERTICAL)
        self.frame_listbox = tk.Listbox(box_description_frame, height=14, font=("Arial", 10), exportselection=False)
        self.frame_listbox.config(xscrollcommand=desc_scroll_x.set)
        desc_scroll_x.config(command=self.frame_listbox.xview)
        self.frame_listbox.bind("<<ListboxSelect>>", self.on_frame_selected)
        self.frame_listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        desc_scroll_y.config(command=self.frame_listbox.yview)
        self.frame_listbox.config(yscrollcommand=desc_scroll_y.set)
        desc_scroll_y.pack(side=tk.RIGHT, fill=tk.Y)

        bottom_pane.add(box_description_frame, minsize=220, width=580)

        hex_frame = tk.Frame(bottom_pane)
        edit_bar = ttk.Frame(hex_frame)
        edit_bar.pack(fill=tk.X, pady=(0, 3))
        self.edit_button = ttk.Button(edit_bar, text="编辑 mdat", command=self.open_editor, state="disabled")
        self.undo_button = ttk.Button(edit_bar, text="撤销", command=self.undo_change, state="disabled", width=7)
        self.save_button = ttk.Button(edit_bar, text="另存为…", command=self.save_as, state="disabled", width=9)
        for button in (self.edit_button, self.undo_button, self.save_button):
            button.pack(side=tk.LEFT, padx=(0, 4))
        self.edit_status = ttk.Label(edit_bar, text="选中 mdat 或帧后可编辑")
        self.edit_status.pack(side=tk.LEFT)

        self.tabs = ttk.Notebook(hex_frame)
        self.tabs.pack(fill=tk.BOTH, expand=True)
        self.hex_tab = ttk.Frame(self.tabs)
        self.frame_tab = ttk.Frame(self.tabs)
        self.tabs.add(self.hex_tab, text="Hex 数据")
        self.tabs.add(self.frame_tab, text="帧内容")
        self.preview_info = PreviewText(self.frame_tab, 2)
        self.preview_info.set("在 mdat 或 trun 中选中样本，查看画面或波形。")
        self.preview_info.pack(fill=tk.X, padx=5, pady=4)
        self.preview_status = PreviewText(self.frame_tab, 1)
        self.preview_status.pack(fill=tk.X, padx=5, pady=(0, 4))
        self.preview_raw = PreviewText(self.frame_tab, 2, font=("Courier", 9))
        self.preview_raw.pack(side=tk.BOTTOM, fill=tk.X, padx=5, pady=3)
        self.preview_canvas = tk.Canvas(self.frame_tab, highlightthickness=0, height=200)
        self.preview_background = self.preview_canvas.cget("background")
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self.preview_canvas.bind("<Configure>", self.resize_canvas)
        self.frame_tab.bind("<Configure>", self.resize_preview)

        hex_bar = ttk.Frame(self.hex_tab)
        hex_bar.pack(fill=tk.X)
        self.hex_label = ttk.Label(hex_bar, text="Hex")
        self.hex_label.pack(side=tk.LEFT)
        self.next_hex = ttk.Button(hex_bar, text="下一页", width=8, state="disabled", command=lambda: self.move_hex(1))
        self.prev_hex = ttk.Button(hex_bar, text="上一页", width=8, state="disabled", command=lambda: self.move_hex(-1))
        self.next_hex.pack(side=tk.RIGHT)
        self.prev_hex.pack(side=tk.RIGHT)

        hex_data_frame = tk.Frame(self.hex_tab)
        hex_data_frame.pack(fill=tk.BOTH, expand=True)

        hex_scroll_x = tk.Scrollbar(hex_data_frame, orient=tk.HORIZONTAL)
        hex_scroll_y = tk.Scrollbar(hex_data_frame, orient=tk.VERTICAL)

        self.hex_text = tk.Text(
            hex_data_frame, height=10, wrap="none", font=("Courier", 10),
            yscrollcommand=hex_scroll_y.set, xscrollcommand=hex_scroll_x.set
        )
        self.hex_text.config(state=tk.DISABLED, exportselection=False)
        self.hex_text.tag_configure("changed", background="#ffe090", foreground="#362100")
        self.hex_text.bind("<<Selection>>", self.on_hex_selection)
        self.hex_text.bind("<Double-Button-1>", self.open_editor)

        hex_scroll_x.config(command=self.hex_text.xview)
        hex_scroll_y.config(command=self.hex_text.yview)

        self.hex_text.grid(row=0, column=0, sticky="nsew")
        hex_scroll_y.grid(row=0, column=1, sticky="ns")
        hex_scroll_x.grid(row=1, column=0, sticky="ew")

        hex_data_frame.grid_rowconfigure(0, weight=1)
        hex_data_frame.grid_columnconfigure(0, weight=1)

        bottom_pane.add(hex_frame, minsize=220, width=580)
        vertical_pane.add(bottom_pane)

        try:
            self.stream = NetStream(source) if self.is_network_stream else open(source, 'rb')
            if not self.is_network_stream:
                self.stamp = file_stamp(os.fstat(self.stream.fileno()))
            self.parse_fmp4()
            roots = self.tree.get_children()
            if roots and self.box_ranges[roots[0]][0] != "mdat":
                self.tree.selection_set(roots[0])
        except (OSError, ValueError, RuntimeError) as error:
            messagebox.showerror("打开 MP4 失败", str(error), parent=self.root)
        self.decoder = PreviewDecoder(source, self.stamp)

    def remove_trees(self):
        self.clear_preview()
        self.preview_jobs.shutdown(wait=False)
        self.save_jobs.shutdown(wait=False)
        self.main_frame.destroy()
        if self.stream is None:
            return
        if self.is_network_stream:
            self.stream.session.close()
        else:
            self.stream.close()

    def on_tree_select(self, event=None):
        selected = self.tree.selection()
        if not selected:
            return
        item = self.selected_item = selected[0]
        kind, start, size, header = self.box_ranges[item]
        self.detail_text = self.box_descriptions[item]
        self.frame_info_list = []
        if kind == "mdat":
            if self.media_frames is None:
                self.media_frames = []
                self.media_errors = []
                for track in self.tracks:
                    try:
                        stream = None if self.is_network_stream else self.stream
                        self.media_frames.extend(track.calculate_frame_info(stream))
                    except (ValueError, OSError) as error:
                        self.media_errors.append(f"轨道 {track.trackID} 无法定位样本 · {error}")
                for frames in self.truns.values():
                    self.media_frames.extend(frames)
            self.frame_info_list = [f for f in self.media_frames
                                    if f.offset is not None and start + header <= f.offset < start + size
                                    and f.size is not None and f.offset + f.size <= start + size]
            self.detail_text += f"\n可定位样本数  {len(self.frame_info_list)}（轨道媒体时间，未应用 elst）"
            if not self.frame_info_list:
                self.detail_text += "\n未找到可用索引，请检查 stbl、trun 或初始化段。"
            for message in self.media_errors:
                self.detail_text += "\n" + message
        elif item in self.truns:
            self.frame_info_list = self.truns[item]
        self.rows, self.format_row = self.tables.get(item, (self.frame_info_list, lambda i, f: f.describe()))
        self.show_page(0)

    def show_page(self, page):
        self.clear_preview()
        self.tabs.select(self.hex_tab)
        _, pos, size, _ = self.box_ranges[self.selected_item]
        self.show_hex(pos, size)
        total = len(self.rows)
        pages = max(1, (total + PAGE_ROWS - 1) // PAGE_ROWS)
        self.page = min(max(0, page), pages - 1)
        self.description_label.config(text=f"Box 详情   {self.page + 1}/{pages}")
        self.prev_page.config(state="normal" if self.page else "disabled")
        self.next_page.config(state="normal" if self.page + 1 < pages else "disabled")
        lines = self.detail_text.splitlines()
        self.row_start = len(lines)
        start = self.page * PAGE_ROWS
        lines.extend(self.format_row(i + 1, self.rows[i]) for i in range(start, min(start + PAGE_ROWS, total)))
        self.frame_listbox.delete(0, tk.END)
        self.frame_listbox.insert(tk.END, *lines)
        self.frame_listbox.xview_moveto(0)
        self.frame_listbox.yview_moveto(0)

    def copy_page(self):
        self.root.clipboard_clear()
        self.root.clipboard_append("\n".join(self.frame_listbox.get(0, tk.END)))

    def on_frame_selected(self, event):
        selected = self.frame_listbox.curselection()
        if not selected or not self.frame_info_list:
            return
        row = selected[0] - self.row_start
        if row < 0:
            self.clear_preview()
            self.tabs.select(self.hex_tab)
            _, pos, size, _ = self.box_ranges[self.selected_item]
            self.show_hex(pos, size)
            return
        frame = self.frame_info_list[self.page * PAGE_ROWS + row]
        self.tabs.select(self.frame_tab)
        self.request_preview(frame)
        self.show_hex(frame.offset, frame.size)

    def show_hex(self, start, size, page=0):
        self.hex_start, self.hex_size = start, size
        pages = max(1, ((size or 0) + HEX_PAGE_SIZE - 1) // HEX_PAGE_SIZE)
        self.hex_page = min(max(0, page), pages - 1)
        self.prev_hex.config(state="normal" if self.hex_page else "disabled")
        self.next_hex.config(state="normal" if self.hex_page + 1 < pages else "disabled")
        self.hex_origin = self.hex_end = 0
        self.update_actions()
        self.hex_text.config(state=tk.NORMAL)
        self.hex_text.delete("1.0", tk.END)
        if start is None or size is None or start < 0 or start + size > self.file_size:
            self.hex_text.config(state=tk.DISABLED)
            self.hex_label.config(text="Hex · 样本位置未知或越界")
            return
        delta = self.hex_page * HEX_PAGE_SIZE
        self.hex_label.config(text=f"Hex @ 0x{start + delta:X}   {self.hex_page + 1}/{pages}")
        try:
            self.hex_origin = start + delta
            self.stream.seek(self.hex_origin)
            raw = self.stream.read(min(size - delta, HEX_PAGE_SIZE))
            self.hex_end = self.hex_origin + len(raw)
            data = overlay(raw, self.hex_origin, self.changes)
            self.hex_text.insert(tk.END, self.get_hex_data(data, "hex"))
            if raw != data:
                for i, (a, b) in enumerate(zip(raw, data)):
                    if a != b:
                        column = (i % 16) * 3 + int(i % 16 >= 8)
                        pos = f"{i // 16 + 1}.{column}"
                        self.hex_text.tag_add("changed", pos, pos + "+2c")
        except (OSError, ValueError) as error:
            self.hex_text.insert(tk.END, f"读取失败 · {error}")
        finally:
            self.hex_text.config(state=tk.DISABLED)

    def edit_bounds(self):
        frame = self.active_frame
        if frame is None:
            return self.mdat_ranges.get(self.selected_item)
        if frame.offset is None or not frame.size or frame.size < 0:
            return None
        end = frame.offset + frame.size
        if any(low <= frame.offset < end <= high for low, high in self.mdat_ranges.values()):
            return frame.offset, end
        return None

    def update_actions(self):
        pending = self.changes != self.saved_changes
        if self.saving:
            label = "正在另存，请稍候…"
        elif pending:
            label = f"{len(self.changes)} 处修改 · 未另存" if self.changes else "已撤销到原始内容"
        elif self.changes:
            label = f"{len(self.changes)} 处修改 · 已另存"
        else:
            label = "可双击 Hex 字节或框选范围" if self.edit_bounds() else "选中 mdat 或帧后可编辑"
        self.edit_status.config(text=label)
        self.edit_button.config(state="normal" if self.edit_bounds() and not self.saving else "disabled")
        self.undo_button.config(state="normal" if self.changes and not self.saving else "disabled")
        self.save_button.config(state="normal" if self.changes and not self.saving else "disabled")

    def edited_bytes(self, start, length):
        return overlay(self.read_at(start, length), start, self.changes)

    def hex_index(self, index):
        row, column = map(int, self.hex_text.index(index).split("."))
        if column == 24:  # 第 8、9 字节间有两个空格
            return None
        if column >= 25:
            column -= 1
        if column >= 47 or column % 3 == 2:
            return None
        pos = self.hex_origin + (row - 1) * 16 + column // 3
        return pos if pos < self.hex_end else None

    def open_editor(self, event=None):
        bounds = self.edit_bounds()
        if not bounds or self.saving or self.hex_end <= self.hex_origin:
            return
        low, high = bounds
        start, end = max(low, self.hex_origin), min(high, self.hex_end)
        if event is not None:
            pos = self.hex_index(f"@{event.x},{event.y}")
            if pos is None or not low <= pos < high:
                return "break"
            start, end = pos, pos + 1
        elif self.hex_text.tag_ranges("sel"):
            first = self.hex_index("sel.first")
            last = self.hex_index("sel.last -1c")
            if first is None or last is None or not low <= first <= last < high:
                messagebox.showinfo("选择范围", "请在 Hex 数字区域内选中有效载荷字节，避开头部和右侧字符。", parent=self.root)
                return
            start, end = first, last + 1
        dialog = HexEditDialog(self.root, bounds, start, end - start, self.edited_bytes)
        if dialog.result:
            pos, data = dialog.result
            try:
                self.apply_change(pos, data)
            except (OSError, ValueError) as error:
                messagebox.showerror("修改失败", str(error), parent=self.root)
        return "break"

    def apply_change(self, pos, data):
        bounds = self.edit_bounds()
        if not bounds or not bounds[0] <= pos < pos + len(data) <= bounds[1]:
            raise ValueError("写入范围超出了当前样本或 mdat 有效载荷。")
        before = self.edited_bytes(pos, len(data))
        if data == before:
            return
        # 跳转到实际有变化的第一个字节，长页面中不必手动寻找。
        first = next(i for i, (a, b) in enumerate(zip(before, data)) if a != b)
        last = len(data)
        while data[last - 1] == before[last - 1]:
            last -= 1
        self.changes += (ByteChange(pos + first, data[first:last]),)
        self.refresh_edit(pos + first)

    def undo_change(self):
        if self.changes and not self.saving:
            pos = self.changes[-1].offset
            self.changes = self.changes[:-1]
            self.refresh_edit(pos)

    def refresh_edit(self, pos):
        if self.hex_start is not None and self.hex_size is not None and self.hex_start <= pos < self.hex_start + self.hex_size:
            self.show_hex(self.hex_start, self.hex_size, (pos - self.hex_start) // HEX_PAGE_SIZE)
            self.hex_text.see(f"{(pos-self.hex_origin)//16 + 1}.0")
        self.update_actions()
        if self.active_frame:
            self.request_preview(self.active_frame)

    def save_as(self):
        if not self.changes or self.saving:
            return
        name = urlparse(self.source).path if self.is_network_stream else self.source
        stem, ext = os.path.splitext(os.path.basename(name))
        path = filedialog.asksaveasfilename(parent=self.root, title="另存修改后的媒体文件",
            initialfile=f"{stem or 'media'}_edited{ext or '.mp4'}", defaultextension=ext or ".mp4",
            filetypes=[("媒体文件", "*.mp4 *.m4a *.m4s *.mov"), ("所有文件", "*.*")])
        if not path:
            return
        self.saving = True
        self.update_actions()
        changes = self.changes
        work = self.save_jobs.submit(save_media, self.source, self.stamp, changes, self.file_size, path)

        def check_save():
            if not work.done():
                self.main_frame.after(100, check_save)
                return
            self.saving = False
            if work.exception():
                messagebox.showerror("另存失败", str(work.exception()), parent=self.root)
            else:
                self.saved_changes = changes
                messagebox.showinfo("另存完成", f"已写入 {path}\n原文件保持不变。", parent=self.root)
            self.update_actions()
        self.main_frame.after(50, check_save)

    def may_close(self):
        if self.saving:
            messagebox.showinfo("正在另存", "请等待文件保存完成。", parent=self.root)
            return False
        if self.changes and self.changes != self.saved_changes:
            return messagebox.askyesno("尚未另存", "放弃未保存的 mdat 修改并继续吗？", parent=self.root)
        return True

    def cancel_preview(self):
        if self.preview_stop is not None:
            self.preview_stop.set()
            self.preview_stop = None
        if self.preview_timer is not None:
            self.main_frame.after_cancel(self.preview_timer)
            self.preview_timer = None

    def clear_preview_content(self, message=""):
        self.preview_canvas.delete("all")
        self.preview_canvas.config(bg=self.preview_background)
        self.preview_photo = self.preview_audio = self.preview_scaled = None
        self.preview_status.set(message)

    def clear_preview(self):
        self.cancel_preview()
        if self.active_frame is not None:
            self.preview_jobs.submit(self.decoder.close)
        self.active_frame = None
        self.clear_preview_content()
        self.preview_info.set("在 mdat 或 trun 中选中样本，查看画面或波形。")
        self.preview_raw.set("")

    def request_preview(self, frame):
        # 切帧时只取消旧任务，保留画面或波形直到新预览就绪。
        self.cancel_preview()
        self.active_frame = frame
        self.preview_info.set(frame.describe())
        self.preview_raw.set("")
        if not self.edit_bounds():
            self.clear_preview_content("样本不在可用的 mdat 范围内，无法预览。")
            return
        try:
            head = self.edited_bytes(frame.offset, min(frame.size, 24))
            self.preview_raw.set("样本开头    " + self.to_hex(head))
        except (OSError, ValueError) as error:
            self.clear_preview_content(str(error))
            return
        track = next((t for t in self.tracks if t.trackID == frame.track_id), None)
        if track and track.encrypted:
            self.clear_preview_content("此轨道已加密，可在 Hex 页查看密文。")
            return
        stop = self.preview_stop = Event()
        has_preview = self.preview_photo is not None or self.preview_audio is not None
        self.preview_status.set("正在解码，暂时显示上次预览…" if has_preview else "正在解码所选样本…")

        def start_decode():
            self.preview_timer = None
            if self.preview_canvas.winfo_width() <= 1:
                # 首次从 Hex 切入时，Notebook 可能还未分配画布尺寸。
                self.preview_canvas.update_idletasks()
                if stop.is_set():
                    return
            width = max(160, self.preview_canvas.winfo_width() - 8)
            height = max(90, self.preview_canvas.winfo_height() - 8)
            work = self.preview_jobs.submit(self.decoder.decode, self.changes, frame, width, height, stop)

            def check_preview():
                self.preview_timer = None
                if stop.is_set():
                    return
                if not work.done():
                    self.preview_timer = self.main_frame.after(5, check_preview)
                    return
                try:
                    kind, title, content = work.result()
                    self.draw_preview(kind, content)
                    self.preview_status.set(title + (" · 已应用编辑" if self.changes else ""))
                except Exception as error:
                    self.clear_preview_content(f"无法预览 · {error}")
            check_preview()

        # 合并同一轮事件中的连续选择，等 Tk 完成布局后立即提交解码。
        self.preview_timer = self.main_frame.after_idle(start_decode)

    def draw_preview(self, kind, content):
        if kind == "video":
            self.preview_photo = tk.PhotoImage(master=self.preview_canvas, data=content, format="PPM")
            self.preview_audio = None
        else:
            self.preview_photo = self.preview_scaled = None
            self.preview_audio = content
        self.preview_canvas.config(bg="#111923")
        self.resize_canvas()

    def resize_canvas(self, event=None):
        canvas = self.preview_canvas
        w, h = max(1, canvas.winfo_width()), max(1, canvas.winfo_height())
        if self.preview_photo is not None:
            factor = max(1, (self.preview_photo.width() + w - 1) // w,
                         (self.preview_photo.height() + h - 1) // h)
            scaled = self.preview_photo.subsample(factor) if factor > 1 else self.preview_photo
            if canvas.find_withtag("video"):
                canvas.itemconfigure("video", image=scaled)
                canvas.coords("video", w / 2, h / 2)
            else:
                canvas.delete("all")
                canvas.create_image(w / 2, h / 2, image=scaled, tags="video")
            self.preview_scaled = scaled
        elif self.preview_audio is not None:
            canvas.delete("all")
            content = self.preview_audio
            canvas.create_line(0, h / 2, w, h / 2, fill="#566578")
            if len(content) < 2:
                return
            points = []
            for i, value in enumerate(content):
                points.extend((i * (w - 1) / (len(content) - 1), h / 2 - value * h * 0.46 / 32768))
            canvas.create_line(*points, fill="#51d4c4", width=1.5)

    def resize_preview(self, event):
        # 只根据面板宽度分配文字行数，切帧和解码状态更新不改变画布布局。
        extra = 1 if event.width < 420 else 0
        self.preview_info.config(height=2 + extra)
        self.preview_status.config(height=1 + extra)
        self.preview_raw.config(height=2 + extra)

    def move_hex(self, step):
        self.show_hex(self.hex_start, self.hex_size, self.hex_page + step)

    def get_hex_data(self, box_data, box_type):
        lines = []
        for i in range(0, len(box_data), 16):
            chunk = box_data[i:i+16]
            raw = (chunk[:8].hex(" ") + "  " + chunk[8:].hex(" ")).upper()
            visible = ''.join(chr(byte) if 32 <= byte <= 126 else '.' for byte in chunk)
            lines.append(f"{raw:<48}    {visible[:8]}  {visible[8:]}")
        return "\n".join(lines)

    def to_hex(self, box_data):
        return box_data.hex(" ").upper()

    def on_hex_selection(self, event):
        try:
            selection = self.hex_text.get(tk.SEL_FIRST, tk.SEL_LAST).strip()
        except tk.TclError:
            return
        try:
            hex_str = selection.replace(" ", "").replace("\n", "")
            if len(hex_str) % 2 != 0 or len(hex_str) > 32:
                return

            byte_values = [int(hex_str[i:i+2], 16) for i in range(0, len(hex_str), 2)]
            int_value = int.from_bytes(byte_values, byteorder='big')
            self.hex_label.config(text=f"Hex Data: Decimal {int_value}")

        except Exception as e:
            print("Invalid selection:", e)

    def parse_fmp4(self):
        self.file_size = self.stream.seek(0, io.SEEK_END)
        self.read_nested_boxes(0, self.file_size)

    def read_at(self, start, count):
        self.stream.seek(start)
        data = self.stream.read(count)
        if not data or len(data) != count:
            raise ValueError(f"文件截断，位置 {start} 需要 {count} B")
        return data

    def read_nested_boxes(self, start, end, parent_id="", parent_type="", depth=0):
        if depth > 48:
            raise ValueError("嵌套超过 48 层，停止展开")
        while start < end:
            remaining = end - start
            if remaining < 8:
                message = f"尾部剩余 {remaining} B，不足以构成 box 头。"
                if parent_id:
                    self.box_descriptions[parent_id] += "\n" + message
                else:
                    item = self.tree.insert("", "end", text="不完整的头部", values=("?", start, remaining))
                    self.box_ranges[item] = ("?", start, remaining, 0)
                    self.box_descriptions[item] = message
                break
            size, raw = struct.unpack(">I4s", self.read_at(start, 8))
            kind = fourcc(raw)
            extra = ""
            header = 8
            if size == 1 and remaining >= 16:
                size = int.from_bytes(self.read_at(start + 8, 8), "big")
                header = 16
                extra = "  (largesize)"
            elif size == 0:
                size = remaining
                extra = "  (size=0，延伸到末尾)"
            if kind == "uuid":
                header += 16
            invalid = size < header or size > remaining
            label = BOX_INFO.get(kind, "未识别类型").split(" | ", 1)[0]
            item = self.tree.insert(parent_id, "end", text=f"{kind}  ·  {label}", values=(kind, start, size))
            self.box_ranges[item] = (kind, start, remaining if invalid else size, header)
            purpose = BOX_INFO.get(kind, "未识别的类型 | 可在右侧查看该 box 的原始字节。")
            title = f"{kind}  ·  {purpose}\n文件偏移  {start} (0x{start:X})    size  {size} B{extra}"
            if invalid:
                self.box_descriptions[item] = title + f"\n长度异常 · 头部需要 {header} B，父范围剩余 {remaining} B。"
                break
            pos = start + header
            end_pos = start + size
            title += f"\n头部  {header} B    有效载荷  {size - header} B    范围  [{pos}, {end_pos})"
            if kind == "uuid":
                title += f"\nuser_type  {uuid.UUID(bytes=self.read_at(pos - 16, 16))}"
            self.box_descriptions[item] = title
            if kind == "mdat" and depth == 0 and pos < end_pos:
                self.mdat_ranges[item] = (pos, end_pos)
                self.box_descriptions[item] += "\n双击 Hex 数字修改单字节，或选中范围后点“编辑 mdat”。"
            try:
                child_start = self.read_contents(item, kind, parent_type, pos, end_pos)
                if child_start is not None:
                    self.read_nested_boxes(child_start, end_pos, item, kind, depth + 1)
                    children = self.tree.get_children(item)
                    names = Counter(self.box_ranges[c][0] for c in children)
                    summary = "  ".join(f"{key} × {n}" for key, n in names.items())
                    self.box_descriptions[item] += f"\n直接子项  {len(children)} 个    {summary}"
                    if item in self.entry_counts and self.entry_counts[item] != len(children):
                        self.box_descriptions[item] += "\n声明的条目数与实际子项数不一致。"
            except (ValueError, struct.error, IndexError, OverflowError, NotImplementedError) as error:
                self.box_descriptions[item] += f"\n字段解析未完成 · {error}"
            start = end_pos

    def read_contents(self, item, kind, parent, pos, end):
        size = end - pos
        if kind == "moof":
            self.moof_startPos = self.box_ranges[item][1]
            self.next_data = self.moof_startPos
        if kind in ("trak", "traf"):
            self.currentTrak = None
        if kind in CONTAINERS or parent == "ilst":
            return pos
        if kind in {"mdat", "free", "skip", "wide", "uuid"}:
            return None
        if parent == "stsd":
            data = self.read_at(pos, min(size, 78)) if size else b""
            text, consumed = self.parse_sample_entry(kind, data)
            self.box_descriptions[item] += "\n" + text
            if consumed is not None and consumed > size:
                raise ValueError(f"采样条目至少需要 {consumed} B")
            return pos + consumed if consumed is not None else None
        if kind in ("meta", "stsd", "dref"):
            prefix = self.read_at(pos, min(size, 8)) if size else b""
            if kind == "meta" and prefix[4:8] == b"hdlr":
                self.box_descriptions[item] += "\nQuickTime 布局，无 FullBox 头。"
                return pos
            self.box_descriptions[item] += self.full_box(prefix)
            if kind == "meta":
                return pos + 4
            count = Fields(prefix, 4).number()
            self.entry_counts[item] = count
            self.box_descriptions[item] += f"\nentry_count  {count}（声明条目数）"
            return pos + 8
        if size > 64 * 1024 * 1024:
            self.box_descriptions[item] += "\n载荷超过 64 MiB，按页查看原始字节。"
            return None
        data = self.read_at(pos, size) if size else b""
        if kind in FULL_BOXES:
            self.box_descriptions[item] += self.full_box(data)
        text = self.get_box_description(kind, data, item)
        if text:
            self.box_descriptions[item] += "\n" + text
        return None

    @staticmethod
    def full_box(data):
        version, flags = Fields(data).unpack("B3s")
        return f"\nFullBox    version  {version}    flags  0x{flags.hex().upper()}"

    def parse_sample_entry(self, kind, data):
        if kind in ("encv", "enca") and self.currentTrak:
            self.currentTrak.encrypted = True
        ref = Fields(data, 6).number(2)
        text = f"data_reference_index  {ref}（对应 dref）"
        if kind in VIDEO_ENTRIES:
            width, height, xres, yres, count, name, depth = Fields(data, 24).unpack("HHII4xH32sH2x")
            encoder = name[1:1 + min(31, name[0])].decode("utf-8", "replace")
            text += (f"\nwidth × height  {width} × {height} px（编码尺寸）"
                     f"\n分辨率  {xres / 65536:g} × {yres / 65536:g} dpi"
                     f"\nframe_count  {count}（每样本帧数）    depth  {depth} bit"
                     f"\ncompressorname  {encoder or '未指定'}")
            return text, 78
        if kind in AUDIO_ENTRIES:
            version, revision, vendor, channels, bits, mode, packet, rate = Fields(data, 8).unpack("HHIHHhHI")
            rate /= 65536
            if version == 2:
                rate, channels, bits = Fields(data, 32).unpack("dI4xI")
            text += (f"\n采样条目版本  {version}    revision  {revision}    vendor  0x{vendor:08X}"
                     f"\nchannelcount  {channels}    samplesize  {bits} bit"
                     f"\nsamplerate  {rate:g} Hz    compression_id  {mode}    packet_size  {packet}")
            return text, {0: 28, 1: 44, 2: 64}.get(version)
        return text, 8 if kind == "wvtt" else None

    def get_box_description(self, kind, data, item):
        if kind in ("ftyp", "styp"):
            major, minor = Fields(data).unpack("4sI")
            brands = "  ".join(fourcc(data[i:i+4]) for i in range(8, len(data), 4))
            return (f"major_brand  {fourcc(major)}（主品牌）\nminor_version  {minor} (0x{minor:08X})"
                    f"\ncompatible_brands  {brands or '无'}")
        if kind in ("mvhd", "mdhd", "tkhd"):
            return self.describe_header(kind, data)
        if kind in ("stts", "ctts", "stsz", "stz2", "stsc", "stss", "stco", "co64", "elst"):
            return self.describe_table(kind, data, item)
        if kind == "trun":
            return self.get_trun_description(data, item)
        if kind == "sidx":
            _, start, size, _ = self.box_ranges[item]
            return self.get_sidx_description(start, size, data, item)
        if kind in ("saio", "saiz", "senc"):
            return self.describe_aux(kind, data, item)
        method = getattr(self, f"get_{kind}_description", None)
        if method:
            return method(data)
        return self.describe_extra(kind, data, item)

    def describe_header(self, kind, data):
        version = data[0]
        if version not in (0, 1):
            raise ValueError(f"不支持的头部版本 {version}")
        f = Fields(data, 4)
        width = 8 if version else 4
        creation, modification = f.number(width), f.number(width)
        lines = [f"creation_time  {mp4_time(creation)}", f"modification_time  {mp4_time(modification)}"]
        if kind == "tkhd":
            track_id = f.number()
            f.take(4)
            self.currentTrak = self.get_or_create_track(track_id)
            flags = int.from_bytes(data[1:4], "big")
            states = [label for bit, label in [(1, "启用"), (2, "参与播放"), (4, "预览"), (8, "保持宽高比")] if flags & bit]
            lines.append(f"track_ID  {track_id}    标志  {'、'.join(states) or '未启用'}")
            scale = self.timescale
            lines.append(f"电影时基  {scale or '未知'} tick/s")
        else:
            scale = f.number()
            if kind == "mvhd":
                self.timescale = scale
            elif self.currentTrak:
                self.currentTrak.timescale = scale
            lines.append(f"timescale  {scale} tick/s（每秒的时间单位数）")
        duration = f.number(width)
        unknown = duration == (1 << (8 * width)) - 1
        lines.append("duration  " + ("未指定" if unknown else time_value(duration, scale)))
        if kind == "mdhd":
            code, quality = f.unpack("HH")
            chars = [(code >> shift) & 31 for shift in (10, 5, 0)]
            lang = ''.join(chr(96 + v) for v in chars) if all(1 <= v <= 26 for v in chars) else "未指定"
            lines.append(f"language  {lang} (0x{code:04X})    pre_defined  {quality}")
        else:
            if kind == "mvhd":
                self.duration = duration
                rate, volume = f.unpack("ih10x")
                lines.append(f"rate  {rate / 65536:g} 倍（建议播放速率）")
            else:
                layer, alternate, volume = f.unpack("8xhhh2x")
                lines.append(f"layer  {layer}（显示层）    alternate_group  {alternate}（互斥组）")
            lines.append(f"volume  {volume / 256:g}（1 为正常音量）")
            matrix = f.unpack("9i")
            values = [value / (1 << (30 if i % 3 == 2 else 16)) for i, value in enumerate(matrix)]
            lines.append("matrix  显示变换矩阵（已换算定点数）")
            lines.extend("    " + "    ".join(f"{v:g}" for v in values[i:i+3]) for i in (0, 3, 6))
            if kind == "mvhd":
                f.take(24)
                lines.append(f"next_track_ID  {f.number()}（下一轨道编号）")
            else:
                w, h = f.unpack("II")
                lines.append(f"width × height  {w / 65536:g} × {h / 65536:g}（轨道显示尺寸）")
        return "\n".join(lines)

    def get_hdlr_description(self, data):
        handler = fourcc(Fields(data, 8).take(4))
        if self.currentTrak and self.currentTrak.handler_type == "unknown":
            self.currentTrak.handler_type = handler
        name = data[24:].split(b'\0')[0].decode("utf-8", "replace")
        label = {"vide": "视频", "soun": "音频", "subt": "字幕", "text": "文本",
                 "sbtl": "字幕", "hint": "提示轨", "mdir": "元数据", "mdta": "元数据"}
        return f"handler_type  {handler}（{label.get(handler, '其他')}）\nname  {name or '未指定'}"

    def describe_table(self, kind, data, item):
        track = self.currentTrak
        scale = track.timescale if track else 0
        f = Fields(data, 4)
        version = data[0]
        if kind in ("stsz", "stz2"):
            field, count = f.unpack("II")
            if kind == "stsz":
                if field and count > 10000000:
                    raise ValueError(f"固定样本数 {count} 超出展开上限，单个样本 {field} B")
                rows = [field] * count if field else [v for v, in f.rows("I", count)]
                mode = f"sample_size  {field} B" if field else "sample_size  0（可变大小）"
            else:
                bits = field & 255
                mode = f"field_size  {bits} bit"
                if bits == 4:
                    raw = f.take((count + 1) // 2)
                    rows = [v for b in raw for v in (b >> 4, b & 15)][:count]
                elif bits in (8, 16):
                    rows = [v for v, in f.rows("B" if bits == 8 else "H", count)]
                else:
                    raise ValueError(f"无效的 field_size {bits}")
            if track:
                track.stsz = rows
            self.tables[item] = (rows, lambda i, v: f"样本 #{i}    {v} B")
            summary = f"sample_count  {count}    {mode}\n样本总大小  {sum(rows)} B"
            if rows:
                summary += f"    最小 {min(rows)} B    最大 {max(rows)} B    平均 {sum(rows) / count:.1f} B"
            return summary

        count = f.number()
        formats = {"stts": "II", "ctts": "Ii" if version == 1 else "II", "stsc": "III",
                   "stco": "I", "co64": "Q", "stss": "I", "elst": "Qqi" if version == 1 else "Iii"}
        rows = f.rows(formats[kind], count)
        lines = [f"entry_count  {count}"]
        if kind in ("stco", "co64", "stss"):
            rows = [v for v, in rows]
            if kind == "stss":
                fmt = lambda i, v: f"#{i}    同步样本 sample_number  {v}"
            else:
                fmt = lambda i, v: f"块 #{i}    chunk_offset  {v} B (0x{v:X})"
        elif kind in ("stts", "ctts"):
            samples = sum(n for n, _ in rows)
            lines.append(f"覆盖样本数  {samples}    轨道时基  {scale or '未知'} tick/s")
            if kind == "stts":
                total = sum(n * d for n, d in rows)
                lines.append("总解码时长  " + time_value(total, scale))
                if total and scale:
                    lines.append(f"平均样本率  {samples * scale / total:.3f} 样本/s")
                field = "sample_delta"
            else:
                field = "sample_offset"
            fmt = lambda i, v: f"#{i}    sample_count {v[0]}    {field}  {time_value(v[1], scale)}"
        elif kind == "stsc":
            fmt = lambda i, v: (f"#{i}    first_chunk {v[0]}    samples_per_chunk {v[1]}"
                                f"    sample_description_index {v[2]}（stsd）")
        else:
            def fmt(i, v):
                media_scale = track.timescale if track else 0
                media = "空编辑 (-1)" if v[1] == -1 else time_value(v[1], media_scale)
                return (f"#{i}    segment_duration {time_value(v[0], self.timescale)}"
                        f"    media_time {media}    media_rate {v[2] / 65536:g}")
        if track:
            setattr(track, "stco" if kind == "co64" else kind, rows)
        self.tables[item] = rows, fmt
        return "\n".join(lines)

    def get_sidx_description(self, start, size, data, item):
        f = Fields(data, 4)
        ref, scale = f.unpack("II")
        pts, first = f.unpack("QQ" if data[0] else "II")
        count, = f.unpack("2xH")
        rows = []
        pos = start + size + first
        for value, duration, sap in f.rows("III", count):
            length = value & 0x7fffffff
            target = "子索引" if value >> 31 else "媒体段"
            rows.append(f"{target}  @{pos}    {length} B    时长 {time_value(duration, scale)}"
                        f"    starts_with_SAP {sap >> 31}    SAP_type {(sap >> 28) & 7}"
                        f"    SAP_delta_time {sap & 0xfffffff}")
            pos += length
        self.tables[item] = rows, lambda i, line: f"#{i}    {line}"
        return (f"reference_ID  {ref}    timescale  {scale} tick/s"
                f"\nearliest_presentation_time  {time_value(pts, scale)}"
                f"\nfirst_offset  {first} B    reference_count  {count}")

    def get_or_create_track(self, track_id):
        for track in self.tracks:
            if track.trackID == track_id:
                return track
        track = TRACK()
        track.trackID = track_id
        self.tracks.append(track)
        return track

    def get_trex_description(self, data):
        track_id, desc, duration, size, flags = Fields(data, 4).unpack("5I")
        track = self.get_or_create_track(track_id)
        track.defaults = dict(description=desc, duration=duration, size=size, flags=flags)
        return (f"track_ID  {track_id}    default_sample_description_index  {desc}"
                f"\ndefault_sample_duration  {time_value(duration, track.timescale)}"
                f"\ndefault_sample_size  {size} B\ndefault_sample_flags  {sample_flags(flags)}")

    def get_tfhd_description(self, data):
        flags = int.from_bytes(data[1:4], "big")
        f = Fields(data, 4)
        track_id = f.number()
        track = self.get_or_create_track(track_id)
        defaults = track.defaults.copy()
        lines = [f"track_ID  {track_id}    {track.handler_type}"]
        if not track.timescale and track_id not in self.asked_timescale:
            self.asked_timescale.add(track_id)
            scale = simpledialog.askinteger("缺少轨道时基",
                f"轨道 {track_id} 缺少 mdhd。可输入初始化段的 timescale，取消则显示原始 tick。",
                parent=self.root, minvalue=1)
            track.timescale = scale or 0
        if flags & 1:
            base, source = f.number(8), "显式指定"
        elif flags & 0x020000:
            base, source = self.moof_startPos, "default-base-is-moof"
        else:
            base, source = self.next_data, "首轨取 moof 起点，后续轨取前一轨数据末尾"
        lines.append(f"base_data_offset  {base if base is not None else '未知'}（{source}）")
        if flags & 0x010000:
            lines.append("duration-is-empty  本分片无样本")
        for mask, key, label in ((2, 'description', 'sample_description_index'),
                                 (8, 'duration', 'default_sample_duration'),
                                 (16, 'size', 'default_sample_size'),
                                 (32, 'flags', 'default_sample_flags')):
            if flags & mask:
                defaults[key] = f.number()
            if key in defaults:
                value = defaults[key]
                if key == "flags":
                    value = sample_flags(value)
                elif key == "duration":
                    value = time_value(value, track.timescale)
                elif key == "size":
                    value = f"{value} B"
                origin = "tfhd" if flags & mask else "trex"
                lines.append(f"{label}  {value}（{origin}）")
        self.currentTrak = track
        self.fragment_defaults = defaults
        self.base_data_offset = self.next_data = base
        return "\n".join(lines)

    def get_tfdt_description(self, data):
        dts = Fields(data, 4).number(8 if data[0] else 4)
        track = self.currentTrak
        if track:
            track.cumulativeTime = dts
        return f"baseMediaDecodeTime  {time_value(dts, track.timescale if track else 0)}"

    def get_trun_description(self, data, item):
        track = self.currentTrak
        if not track:
            raise ValueError("本 traf 缺少有效的 tfhd")
        flags = int.from_bytes(data[1:4], "big")
        f = Fields(data, 4)
        count = f.number()
        lines = [f"track_ID  {track.trackID}    sample_count  {count}    轨道时基  {track.timescale or '未知'} tick/s"]
        pos = self.next_data
        if flags & 1:
            relative = f.number(signed=True)
            base = self.base_data_offset
            pos = base + relative if base is not None else None
            lines.append(f"data_offset  {relative:+d} B    首样本绝对位置  {pos if pos is not None else '未知'}")
        first_flags = f.number() if flags & 4 else None
        if first_flags is not None:
            lines.append(f"first_sample_flags  {sample_flags(first_flags)}")
        labels = [key for mask, key in ((0x100, "duration"), (0x200, "size"), (0x400, "flags"),
                                        (0x800, "composition_time_offset")) if flags & mask]
        if count > 1000000 or count * len(labels) * 4 > len(data) - f.pos:
            raise ValueError(f"样本数 {count} 超过载荷长度或单次展开上限")
        lines.append("逐样本字段  " + (", ".join(labels) or "全部使用默认值"))
        frames = []
        if track.cumulativeTime is not None:
            lines.append("首样本 DTS  " + time_value(track.cumulativeTime, track.timescale))
        lines.append("时间取轨道原值，未应用编辑列表或播放器时间平移。")
        start = pos
        defaults = self.fragment_defaults
        dts = track.cumulativeTime
        for i in range(count):
            duration = f.number() if flags & 0x100 else defaults.get("duration")
            size = f.number() if flags & 0x200 else defaults.get("size")
            value = f.number() if flags & 0x400 else defaults.get("flags")
            if i == 0 and first_flags is not None:
                value = first_flags
            cto = f.number(signed=data[0] == 1) if flags & 0x800 else 0
            pts = dts + cto if dts is not None else None
            label = sample_flags(value)
            if flags & 0x800:
                label += f"  CTO {cto} tick"
            frames.append(FrameInfo(i + 1, track.trackID, dts, pts, duration, pos, size, label, track.timescale))
            dts = dts + duration if dts is not None and duration is not None else None
            pos = pos + size if pos is not None and size is not None else None
        if pos is not None:
            lines.append(f"样本数据范围  [{start}, {pos})    合计 {pos - start} B")
        else:
            lines.append("样本大小或基地址未知，无法完整定位。")
        if dts is not None:
            lines.append("解码时长  " + time_value(dts - track.cumulativeTime, track.timescale))
        self.next_data = pos
        track.cumulativeTime = dts
        self.truns[item] = frames
        return "\n".join(lines)

    def get_pssh_description(self, data):
        f = Fields(data, 4)
        system = uuid.UUID(bytes=f.take(16))
        names = {"edef8ba9-79d6-4ace-a3c8-27dcd51d21ed": "Widevine",
                 "9a04f079-9840-4286-ab92-e65be0885f95": "PlayReady",
                 "1077efec-c0b2-4d02-ace3-3c1e52e2fb4b": "Common SystemID"}
        lines = [f"SystemID  {system}  {names.get(str(system), '')}"]
        if data[0] == 1:
            count = f.number()
            kids = f.take(count * 16)
            lines.append(f"KID_count  {count}")
            for i in range(min(count, 32)):
                lines.append(f"KID #{i+1}  {uuid.UUID(bytes=kids[i*16:i*16+16])}")
            if count > 32:
                lines.append("其余 KID 请查看原始字节。")
        length = f.number()
        payload = f.take(length)
        lines.append(f"DataSize  {length} B    数据预览  {payload[:48].hex(' ')}")
        return "\n".join(lines)

    def get_tenc_description(self, data):
        f = Fields(data, 5)
        pattern, protected, iv_size = f.unpack("BBB")
        kid = uuid.UUID(bytes=f.take(16))
        if self.currentTrak:
            self.currentTrak.iv_size = iv_size
        lines = [f"default_isProtected  {protected}", f"default_Per_Sample_IV_Size  {iv_size} B",
                 f"default_KID  {kid}"]
        if data[0]:
            lines.append(f"每组加密块数  {pattern >> 4}    跳过块数  {pattern & 15}")
        if protected and not iv_size:
            lines.append("constant_IV  " + f.take(f.number(1)).hex())
        return "\n".join(lines)

    def describe_aux(self, kind, data, item):
        flags = int.from_bytes(data[1:4], "big")
        f = Fields(data, 4)
        lines = []
        if kind in ("saio", "saiz") and flags & 1:
            lines.append(f"aux_info_type  {fourcc(f.take(4))}    parameter  {f.number()}")
        if kind == "saio":
            count = f.number()
            lines.append(f"entry_count  {count}")
            offsets = f.rows("Q" if data[0] else "I", count)
            self.tables[item] = offsets, lambda i, row: f"#{i}    offset  {row[0]} B"
        elif kind == "saiz":
            default, count = f.unpack("BI")
            lines.append(f"default_sample_info_size  {default} B    sample_count  {count}")
            if not default:
                self.tables[item] = f.take(count), lambda i, value: f"#{i}    辅助信息  {value} B"
        else:
            iv_size = self.currentTrak.iv_size if self.currentTrak else None
            if flags & 1:
                algorithm, iv_size = f.number(3), f.number(1)
                lines.append(f"AlgorithmID  {algorithm}    KID  {uuid.UUID(bytes=f.take(16))}")
            count = f.number()
            lines.append(f"sample_count  {count}")
            if iv_size is None and not flags & 2 and count and len(data) - f.pos in (count * 8, count * 16):
                iv_size = (len(data) - f.pos) // count
                lines.append("根据剩余长度推断 IV 长度")
            if iv_size not in (0, 8, 16):
                return "\n".join(lines + ["IV 长度未知，请结合 tenc 查看。"])
            lines.append(f"IV 大小  {iv_size} B")
            rows = []
            if iv_size or flags & 2:
                for i in range(count):
                    label = f"IV  {f.take(iv_size).hex()}" if iv_size else "常量 IV"
                    if flags & 2:
                        pairs = f.rows("HI", f.number(2))
                        label += "    子样本 (明文 B, 加密 B)  " + str(pairs)
                    rows.append(label)
                self.tables[item] = rows, lambda i, value: f"#{i}    {value}"
        return "\n".join(lines)

    def describe_extra(self, kind, data, item):
        f = Fields(data, 4 if kind in FULL_BOXES else 0)
        if kind == "mfhd":
            return f"sequence_number  {f.number()}"
        if kind == "mehd":
            return "fragment_duration  " + time_value(f.number(8 if data[0] else 4), self.timescale)
        if kind == "mfro":
            return f"mfra_size  {f.number()} B"
        if kind == "tfra":
            track_id, widths, count = f.unpack("III")
            width = 8 if data[0] else 4
            rows = []
            for _ in range(count):
                ts, pos = f.number(width), f.number(width)
                traf, trun, sample = [f.number(1 + ((widths >> shift) & 3)) for shift in (4, 2, 0)]
                rows.append(f"time {ts} tick    moof_offset {pos}    traf {traf}    trun {trun}    sample {sample}")
            self.tables[item] = rows, lambda i, row: f"#{i}    {row}"
            return f"track_ID  {track_id}    number_of_entry  {count}"
        if kind == "emsg":
            if data[0]:
                scale, pts, duration, event = f.unpack("IQII")
                uri, value = f.text(), f.text()
            else:
                uri, value = f.text(), f.text()
                scale, pts, duration, event = f.unpack("IIII")
            label = "presentation_time" if data[0] else "presentation_time_delta"
            return (f"scheme_id_uri  {uri}\nvalue  {value}    id  {event}\ntimescale  {scale} tick/s"
                    f"\n{label}  {time_value(pts, scale)}\nevent_duration  {time_value(duration, scale)}"
                    f"\nmessage_data  {len(data) - f.pos} B")
        if kind == "vmhd":
            mode, r, g, b = f.unpack("4H")
            return f"graphicsmode  {mode}    opcolor  ({r}, {g}, {b})"
        if kind == "smhd":
            return f"balance  {f.number(2, signed=True) / 256:g}（8.8 定点数）"
        if kind == "url ":
            return "数据来源  当前文件" if data[3] & 1 else "location  " + f.text()
        if kind == "urn ":
            return f"name  {f.text()}\nlocation  {f.text()}"
        if kind == "data":
            type_code, locale = f.unpack("II")
            value = data[8:]
            if type_code in (1, 2):
                text = value[:4096].decode("utf-8" if type_code == 1 else "utf-16-be", "replace")
            elif type_code in (21, 22) and len(value) <= 8:
                text = str(int.from_bytes(value, "big", signed=type_code == 21))
            else:
                text = f"{len(value)} B    {value[:32].hex(' ')}"
            return f"数据类型  {type_code}    locale  {locale}\n值  {text}"
        if kind == "sdtp":
            self.tables[item] = data[4:], lambda i, v: (
                f"#{i}    is_leading {v >> 6}    depends_on {(v >> 4) & 3}"
                f"    is_depended_on {(v >> 2) & 3}    has_redundancy {v & 3}")
            return f"样本数  {len(data) - 4}"
        if kind in ("sbgp", "sgpd"):
            lines = [f"grouping_type  {fourcc(f.take(4))}"]
            if kind == "sgpd":
                if data[0] >= 1:
                    lines.append(f"default_length  {f.number()} B")
                if data[0] >= 2:
                    lines.append(f"default_sample_description_index  {f.number()}")
                lines.append(f"entry_count  {f.number()}")
            else:
                if data[0] == 1:
                    lines.append(f"grouping_type_parameter  {f.number()}")
                count = f.number()
                lines.append(f"entry_count  {count}")
                self.tables[item] = f.rows("II", count), lambda i, v: (
                    f"#{i}    sample_count {v[0]}    group_description_index {v[1]}")
            return "\n".join(lines)
        if kind == "frma":
            return "data_format  " + fourcc(f.take(4))
        if kind == "schm":
            text = f"scheme_type  {fourcc(f.take(4))}    scheme_version  0x{f.number():08X}"
            return text + ("\nscheme_uri  " + f.text() if data[3] & 1 else "")
        if kind == "fiel":
            fields, order = f.unpack("BB")
            label = {1: "逐行", 2: "隔行"}.get(fields, "未知")
            return f"field_count  {fields}（{label}）    field_order  {order}"
        if kind == "pasp":
            w, h = f.unpack("II")
            return f"hSpacing  {w}    vSpacing  {h}\n像素宽高比  {w}:{h}"
        if kind == "btrt":
            buf, peak, avg = f.unpack("III")
            return f"bufferSizeDB  {buf} B\nmaxBitrate  {peak} bit/s\navgBitrate  {avg} bit/s"
        if kind == "colr":
            key = fourcc(f.take(4))
            lines = [f"colour_type  {key}"]
            if key in ("nclx", "nclc"):
                p, t, m = f.unpack("HHH")
                primaries = {1: "BT.709", 9: "BT.2020", 12: "Display P3"}
                transfer = {1: "BT.709", 13: "sRGB", 16: "PQ", 18: "HLG"}
                matrix = {0: "RGB", 1: "BT.709", 9: "BT.2020 NCL", 10: "BT.2020 CL"}
                lines.extend([f"colour_primaries  {p} {primaries.get(p, '')}",
                              f"transfer_characteristics  {t} {transfer.get(t, '')}",
                              f"matrix_coefficients  {m} {matrix.get(m, '')}"])
                if key == "nclx":
                    lines.append("量化范围  " + ("全范围" if f.number(1) & 128 else "有限范围"))
            return "\n".join(lines)
        if kind == "clli":
            peak, avg = f.unpack("HH")
            return f"MaxCLL  {peak} nit\nMaxFALL  {avg} nit"
        if kind == "av1C":
            version, config, flags, delay = f.unpack("4B")
            depth = 8 if not flags & 64 else (12 if flags & 32 else 10)
            return (f"version  {version & 127}    seq_profile  {config >> 5}    seq_level_idx_0  {config & 31}"
                    f"\n位深  {depth} bit    monochrome  {(flags >> 4) & 1}    configOBUs  {len(data) - 4} B")
        if kind == "dOps":
            version, channels, skip, rate, gain, mapping = f.unpack("BBHIhB")
            return (f"version  {version}    声道数  {channels}    pre_skip  {skip} 样本"
                    f"\n输入采样率  {rate} Hz    增益  {gain / 256:g} dB    映射族  {mapping}")
        if data:
            return "载荷预览  " + self.to_hex(data[:32]) + (" …" if len(data) > 32 else "")

    @staticmethod
    def read_descriptor(f):
        tag = f.number(1)
        size = 0
        for _ in range(4):
            b = f.number(1)
            size = (size << 7) | (b & 127)
            if not b & 128:
                return tag, Fields(f.take(size))
        raise ValueError("描述符长度占用超过 4 字节")

    def get_iods_description(self, data):
        tag, f = self.read_descriptor(Fields(data, 4))
        flags = f.number(2)
        return (f"tag  0x{tag:02X}    描述符大小  {len(f.data)} B"
                f"\nobjectDescriptorID  {flags >> 6}    URL_flag  {(flags >> 5) & 1}")

    def get_esds_description(self, data):
        tag, es = self.read_descriptor(Fields(data, 4))
        lines = [f"ES_Descriptor  0x{tag:02X}    {len(es.data)} B"]
        if tag == 3:
            es_id, flags = es.unpack("HB")
            lines.append(f"ES_ID  {es_id}    streamPriority  {flags & 31}")
            if flags & 128:
                lines.append(f"dependsOn_ES_ID  {es.number(2)}")
            if flags & 64:
                es.take(es.number(1))
            if flags & 32:
                lines.append(f"OCR_ES_Id  {es.number(2)}")
            tag, es = self.read_descriptor(es)
        if tag != 4:
            return "\n".join(lines)
        obj, stream_type = es.unpack("BB")
        lines.extend([f"DecoderConfigDescriptor  0x04    {len(es.data)} B",
                      f"objectTypeIndication  0x{obj:02X}    streamType  {stream_type >> 2}",
                      f"bufferSizeDB  {es.number(3)} B",
                      f"maxBitrate  {es.number()} bit/s    avgBitrate  {es.number()} bit/s"])
        if es.pos < len(es.data):
            tag, cfg = self.read_descriptor(es)
            lines.append(f"解码配置  tag 0x{tag:02X}    {len(cfg.data)} B    {cfg.data[:32].hex(' ')}")
            if tag == 5 and obj in (0x40, 0x66, 0x67, 0x68):
                bits = BitReader(cfg.data)
                profile = bits.read_bits(5)
                if profile == 31:
                    profile = 32 + bits.read_bits(6)
                types = {1: "AAC Main", 2: "AAC LC", 3: "AAC SSR", 5: "SBR", 29: "PS"}
                i = bits.read_bits(4)
                rates = [96000, 88200, 64000, 48000, 44100, 32000, 24000,
                         22050, 16000, 12000, 11025, 8000, 7350, "保留", "保留"]
                rate = bits.read_bits(24) if i == 15 else rates[i]
                channels = bits.read_bits(4)
                lines.extend([f"audioObjectType  {profile}  {types.get(profile, '')}",
                              f"samplingFrequencyIndex  {i}    采样率  {rate} Hz",
                              f"channelConfiguration  {channels}（0 时需结合 PCE）"])
        return "\n".join(lines)

    def get_mdcv_description(self, data):
        f = Fields(data)
        lines = []
        for label in ("绿色原色", "蓝色原色", "红色原色", "白点"):
            x, y = f.unpack("HH")
            lines.append(f"{label}  ({x / 50000:.5f}, {y / 50000:.5f})")
        highest, lowest = f.unpack("II")
        lines.append(f"亮度范围  {lowest / 10000:.4f} ~ {highest / 10000:.4f} nit")
        return "\n".join(lines)

    def get_avcC_description(self, data):
        f = Fields(data)
        version, profile, compat, level, length, count = f.unpack("6B")
        nal_size = (length & 3) + 1
        if self.currentTrak:
            self.currentTrak.codec_type = "avcc"
            self.currentTrak.nal_size = nal_size
        profiles = {66: "Baseline", 77: "Main", 88: "Extended", 100: "High",
                    110: "High 10", 122: "High 4:2:2", 244: "High 4:4:4 Predictive"}
        lines = [f"configurationVersion  {version}    profile  {profile} {profiles.get(profile, '')}",
                 f"兼容性  0x{compat:02X}    level_idc  {level} (Level {level / 10:.1f})",
                 f"NAL 长度字段  {nal_size} B"]
        self.describe_nals(f, count & 31, "SPS", self.parse_sps, lines)
        self.describe_nals(f, f.number(1), "PPS", self.parse_pps, lines)
        return "\n".join(lines)

    def get_hvcC_description(self, data):
        f = Fields(data)
        version, profile, compatibility = f.unpack("BBI")
        constraints = f.number(6)
        level, spatial, parallel, chroma, luma, chroma_depth, rate, packed, arrays = f.unpack("BHBBBBHBB")
        if self.currentTrak:
            self.currentTrak.codec_type = "hvcc"
            self.currentTrak.nal_size = (packed & 3) + 1
        names = {1: "Main", 2: "Main 10", 3: "Main Still Picture", 4: "Range Extensions"}
        formats = ("单色", "4:2:0", "4:2:2", "4:4:4")
        lines = [f"configurationVersion  {version}    profile_space  {profile >> 6}",
                 f"profile_idc  {profile & 31} {names.get(profile & 31, '')}    tier  {'High' if profile & 32 else 'Main'}",
                 f"general_level_idc  {level} (Level {level / 30:g})",
                 f"兼容性  0x{compatibility:08X}    约束  0x{constraints:012X}",
                 f"色度采样  {formats[chroma & 3]}    亮度位深  {8 + (luma & 7)}    色度位深  {8 + (chroma_depth & 7)}",
                 f"min_spatial_segmentation_idc  {spatial & 4095}    parallelismType  {parallel & 3}",
                 f"avgFrameRate  {rate} (单位 1/256 fps)    numTemporalLayers  {(packed >> 3) & 7}",
                 f"NAL 长度字段  {(packed & 3) + 1} B    参数数组数  {arrays}"]
        for _ in range(arrays):
            kind, count = f.unpack("BH")
            name = {32: "VPS", 33: "SPS", 34: "PPS", 39: "前缀 SEI", 40: "后缀 SEI"}.get(kind & 63, f"NAL {kind & 63}")
            self.describe_nals(f, count, name, self.parse_hevc_sps if name == "SPS" else None, lines)
        return "\n".join(lines)

    def describe_nals(self, f, count, name, parser, lines):
        lines.append(f"{name} 数量  {count}")
        for i in range(count):
            unit = f.take(f.number(2))
            if i >= 8:
                if i == 8:
                    lines.append(f"另有 {count - 8} 项，请查看原始字节。")
                continue
            suffix = " …" if len(unit) > 64 else ""
            lines.append(f"{name} #{i+1}    {len(unit)} B    {self.to_hex(unit[:64])}{suffix}")
            if parser:
                try:
                    rbsp = unit.replace(b"\x00\x00\x03", b"\x00\x00")
                    fields = parser(rbsp)
                    lines.extend(f"    {k}  {v}" for k, v in fields.items())
                except (ValueError, NotImplementedError) as error:
                    lines.append(f"    {name} 详细解析未完成 · {error}")

    def parse_sps(self, sps_data):
        if len(sps_data) < 4 or sps_data[0] & 31 != 7:
            return {'error':'no data'}

        reader = BitReader(sps_data)

        forbidden_zero = reader.read_bit()
        nal_ref_idc = reader.read_bits(2)
        nal_unit_type = reader.read_bits(5)

        sps = {
            'profile_idc': reader.read_bits(8),
            'constraint_flags': reader.read_bits(8),
            'level_idc': reader.read_bits(8),
            'seq_parameter_set_id': reader.read_ue(),
        }

        if sps['profile_idc'] in [100, 110, 122, 244, 44, 83, 86, 118, 128]:
            sps['chroma_format_idc'] = reader.read_ue()
            if sps['chroma_format_idc'] == 3:
                sps['separate_colour_plane_flag'] = reader.read_bit()
            sps['bit_depth_luma'] = reader.read_ue() + 8
            sps['bit_depth_chroma'] = reader.read_ue() + 8
            sps['qpprime_y_zero_transform_bypass_flag'] = reader.read_bit()
            sps['seq_scaling_matrix_present_flag'] = reader.read_bit()
            if sps['seq_scaling_matrix_present_flag']:
                raise NotImplementedError("Scaling matrix not implemented")

        sps['log2_max_frame_num'] = reader.read_ue() + 4
        sps['pic_order_cnt_type'] = reader.read_ue()

        if sps['pic_order_cnt_type'] == 0:
            sps['log2_max_pic_order_cnt_lsb'] = reader.read_ue() + 4
        elif sps['pic_order_cnt_type'] == 1:
            sps['delta_pic_order_always_zero_flag'] = reader.read_bit()
            sps['offset_for_non_ref_pic'] = reader.read_se()
            sps['offset_for_top_to_bottom_field'] = reader.read_se()
            sps['num_ref_frames_in_pic_order_cnt_cycle'] = reader.read_ue()
            sps['offset_for_ref_frame'] = [
                reader.read_se() for _ in range(sps['num_ref_frames_in_pic_order_cnt_cycle'])
            ]

        sps['max_num_ref_frames'] = reader.read_ue()
        sps['gaps_in_frame_num_value_allowed_flag'] = reader.read_bit()

        sps['pic_width_in_mbs'] = reader.read_ue() + 1
        sps['pic_height_in_map_units'] = reader.read_ue() + 1
        sps['frame_mbs_only_flag'] = reader.read_bit()

        if not sps['frame_mbs_only_flag']:
            sps['mb_adaptive_frame_field_flag'] = reader.read_bit()

        sps['direct_8x8_inference_flag'] = reader.read_bit()

        sps['width'] = sps['pic_width_in_mbs'] * 16
        sps['height'] = sps['pic_height_in_map_units'] * 16 * (2 - sps['frame_mbs_only_flag'])

        if reader.read_bit():  # frame_cropping_flag
            left, right, top, bottom = [reader.read_ue() for _ in range(4)]
            chroma = 0 if sps.get('separate_colour_plane_flag') else sps.get('chroma_format_idc', 1)
            sps['width'] -= (left + right) * (2 if chroma in (1, 2) else 1)
            sps['height'] -= (top + bottom) * (2 if chroma == 1 else 1) * (2 - sps['frame_mbs_only_flag'])
        sps['vui_parameters_present_flag'] = reader.read_bit()
        if sps['vui_parameters_present_flag']:
            sps.update(self.parse_vui_parameters(reader))
        return sps

    def parse_hevc_sps(self,sps_data):
        reader = BitReader(sps_data)

        nalu_header = reader.read_bits(16)

        sps = {
            'video_parameter_set_id': reader.read_bits(4),
            'max_sub_layers': reader.read_bits(3),
            'temporal_id_nesting_flag': reader.read_bit()
        }
        sps.update(self.parse_hevc_profile_tier_level(reader, sps['max_sub_layers']))

        sps['seq_parameter_set_id'] = reader.read_ue()
        sps['chroma_format_idc'] = reader.read_ue()

        if sps['chroma_format_idc'] == 3:
            sps['separate_colour_plane_flag'] = reader.read_bit()

        sps['pic_width_in_luma_samples'] = reader.read_ue()
        sps['pic_height_in_luma_samples'] = reader.read_ue()

        sps['width'] = sps['pic_width_in_luma_samples']
        sps['height'] = sps['pic_height_in_luma_samples']
        if reader.read_bit():  # conformance_window_flag
            left, right, top, bottom = [reader.read_ue() for _ in range(4)]
            chroma = 0 if sps.get('separate_colour_plane_flag') else sps['chroma_format_idc']
            sps['width'] -= (left + right) * (2 if chroma in (1, 2) else 1)
            sps['height'] -= (top + bottom) * (2 if chroma == 1 else 1)

        return sps

    def parse_vui_parameters(self, reader):
        vui = {}
        vui['aspect_ratio_info_present_flag'] = reader.read_bit()
        if vui['aspect_ratio_info_present_flag']:
            vui['aspect_ratio_idc'] = reader.read_bits(8)
            if vui['aspect_ratio_idc'] == 255:  # Extended_SAR
                vui['sar_width'] = reader.read_bits(16)
                vui['sar_height'] = reader.read_bits(16)

        vui['overscan_info_present_flag'] = reader.read_bit()
        if vui['overscan_info_present_flag']:
            vui['overscan_appropriate_flag'] = reader.read_bit()

        vui['video_signal_type_present_flag'] = reader.read_bit()
        if vui['video_signal_type_present_flag']:
            vui['video_format'] = reader.read_bits(3)
            vui['video_full_range_flag'] = reader.read_bit()
            vui['colour_description_present_flag'] = reader.read_bit()
            if vui['colour_description_present_flag']:
                vui['colour_primaries'] = reader.read_bits(8)
                vui['transfer_characteristics'] = reader.read_bits(8)
                vui['matrix_coefficients'] = reader.read_bits(8)

        vui['chroma_loc_info_present_flag'] = reader.read_bit()
        if vui['chroma_loc_info_present_flag']:
            vui['chroma_sample_loc_type_top_field'] = reader.read_ue()
            vui['chroma_sample_loc_type_bottom_field'] = reader.read_ue()

        vui['timing_info_present_flag'] = reader.read_bit()
        if vui['timing_info_present_flag']:
            vui['num_units_in_tick'] = reader.read_bits(32)
            vui['time_scale'] = reader.read_bits(32)
            vui['fixed_frame_rate_flag'] = reader.read_bit()
            if vui['num_units_in_tick'] > 0 and vui['time_scale'] > 0:
                vui['frame_rate'] = vui['time_scale'] / (2 * vui['num_units_in_tick'])

        return vui

    def parse_pps(self, pps_data):
        if len(pps_data) < 2 or pps_data[0] & 31 != 8:
            return {'error': 'no data'}

        reader = BitReader(pps_data)

        forbidden_zero = reader.read_bit()
        nal_ref_idc = reader.read_bits(2)
        nal_unit_type = reader.read_bits(5)

        pps = {
            'pic_parameter_set_id': reader.read_ue(),
            'seq_parameter_set_id': reader.read_ue(),
            'entropy_coding_mode_flag': reader.read_bit(),
            'bottom_field_pic_order_in_frame_present_flag': reader.read_bit(),
            'num_slice_groups': reader.read_ue() + 1,
        }

        if pps['num_slice_groups'] > 1:
            pps['slice_group_map_type'] = reader.read_ue()
            pps['说明'] = '多切片组，仅解析到映射类型'
            return pps

        pps['num_ref_idx_l0_active'] = reader.read_ue() + 1
        pps['num_ref_idx_l1_active'] = reader.read_ue() + 1
        pps['weighted_pred_flag'] = reader.read_bit()
        pps['weighted_bipred_idc'] = reader.read_bits(2)
        pps['pic_init_qp'] = reader.read_se() + 26
        pps['pic_init_qs'] = reader.read_se() + 26
        pps['chroma_qp_index_offset'] = reader.read_se()
        pps['deblocking_filter_control_present_flag'] = reader.read_bit()
        pps['constrained_intra_pred_flag'] = reader.read_bit()
        pps['redundant_pic_cnt_present_flag'] = reader.read_bit()

        return pps

    def parse_hevc_profile_tier_level(self, reader, max_sub_layers):
        ptl = {
            'general_profile_space': reader.read_bits(2),
            'general_tier_flag': reader.read_bit(),
            'general_profile_idc': reader.read_bits(5),
            'general_profile_compatibility_flags': reader.read_bits(32),
            'general_constraint_indicator_flags': reader.read_bits(48),
            'general_level_idc': reader.read_bits(8)
        }

        presence = [(reader.read_bit(), reader.read_bit()) for _ in range(max_sub_layers)]
        ptl['sub_layer_profile_present_flag'] = [flags[0] for flags in presence]
        ptl['sub_layer_level_present_flag'] = [flags[1] for flags in presence]
        if max_sub_layers:
            reader.read_bits((8 - max_sub_layers) * 2)

        for i in range(max_sub_layers):
            if ptl['sub_layer_profile_present_flag'][i]:
                ptl[f'sub_layer_{i}_profile_space'] = reader.read_bits(2)
                ptl[f'sub_layer_{i}_tier_flag'] = reader.read_bit()
                ptl[f'sub_layer_{i}_profile_idc'] = reader.read_bits(5)
                ptl[f'sub_layer_{i}_profile_compatibility_flags'] = reader.read_bits(32)
                ptl[f'sub_layer_{i}_constraint_indicator_flags'] = reader.read_bits(48)

            if ptl['sub_layer_level_present_flag'][i]:
                ptl[f'sub_layer_{i}_level_idc'] = reader.read_bits(8)

        return ptl

app = None

def select_file(root):
    file_path = filedialog.askopenfilename(title="选择文件", filetypes=[("所有文件", "*.*")])
    if file_path:
        global app
        if app is not None:
            if not app.may_close():
                return
            app.remove_trees()
        app = MP4ParserApp(root, file_path)

def ask_long_url(title="输入URL", prompt="请输入MP4网络流URL:", width=60):
    def on_ok():
        nonlocal url
        url = entry.get()
        dialog.destroy()

    url = None
    dialog = tk.Toplevel()
    dialog.title(title)
    dialog.geometry("600x100")  # 可以根据需要调整窗口大小

    label = tk.Label(dialog, text=prompt)
    label.pack(pady=5)

    entry = tk.Entry(dialog, width=width)
    entry.pack(pady=5)
    entry.focus()

    btn = tk.Button(dialog, text="确定", command=on_ok)
    btn.pack(pady=5)

    dialog.transient()  # 设置为顶层窗口
    dialog.grab_set()
    dialog.wait_window()

    return url

def select_url(root):
    url = ask_long_url("输入URL", "请输入MP4网络流URL:",600)
    if url:
        global app
        if app is not None:
            if not app.may_close():
                return
            app.remove_trees()
        app = MP4ParserApp(root, url)

if __name__ == "__main__":
    root = tk.Tk()
    root.geometry("1200x760")
    try:
        root.iconbitmap("icon.ico")
    except tk.TclError:
        pass

    button_frame = tk.Frame(root)
    button_frame.pack(anchor="w", padx=10, pady=10)

    file_button = tk.Button(button_frame, text="选择本地文件", command=lambda: select_file(root))
    file_button.pack(side=tk.LEFT)

    url_button = tk.Button(button_frame, text="输入网络URL", command=lambda: select_url(root))
    url_button.pack(side=tk.LEFT, padx=10)

    def close_window():
        if app is not None:
            if not app.may_close():
                return
            app.remove_trees()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close_window)
    root.mainloop()
