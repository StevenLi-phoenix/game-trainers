"""本机只渲染最长 60 秒的 NVENC 样段。长片只导出异机可审阅的参数。"""
from __future__ import annotations

import math
import subprocess
import wave
from pathlib import Path

from .common import read_json, read_rows, save


def synthesize(text: str, wav: Path) -> None:
    """预留接口。接入时每段一个 PCM WAV；此工具不会请求任何配音服务。"""
    raise NotImplementedError("尚未接入配音，请提供已录好的 WAV")


def voice_track(folder, output):
    """把录好的 V001.wav 等放回各自时间窗。只补静音，不变速，不截尾。"""
    cues = [v for _,v in read_rows(folder/"voice.jsonl")]
    duration = read_json(folder/"summary.json")["duration"]
    rate = 48000
    parts = []
    for v in cues:
        path = folder/"voices"/(v["cue"]+".wav")
        with wave.open(str(path),"rb") as f:
            if (f.getframerate(),f.getsampwidth(),f.getnchannels(),f.getcomptype()) != (rate,2,1,"NONE"):
                raise ValueError(f"{path} 需为 48 kHz 单声道 16 位 PCM")
            start, end = (round(v[k]*rate) for k in ("start","end"))
            if not 0 < f.getnframes() <= end-start:
                raise ValueError(f"{path} 空白或超窗，请删减台词重录")
            parts.append((start,f.getnframes(),path))
    with Path(output).open("xb") as out, wave.open(out,"wb") as f:
        f.setparams((1,2,rate,0,"NONE","not compressed"))
        cursor = 0
        def silence(n):
            while n > 0:
                k = min(rate,n)
                f.writeframesraw(b"\0\0"*k)
                n -= k
        for start,n,path in parts:
            silence(start-cursor)
            with wave.open(str(path),"rb") as part:
                data = part.readframes(n)
                if len(data) != n*2:
                    raise ValueError(f"{path} WAV 不完整")
                f.writeframesraw(data)
            cursor = start+n
        silence(round(duration*rate)-cursor)


def audio_filter(idx, start, length, label, media=None):
    """start 是片段起点相对这一路 wav 起点的秒数，负值在前面补静音。"""
    prefix = f"[{idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,"
    prefix += {"game": "volume=-13dB,", "voice": "volume=5dB,"}.get(label, "")      # 实测原声 -9 LUFS、解说 -21，不压会盖住人声
    if start > 0:
        prefix += f"atrim=start={start:.6f},asetpts=PTS-STARTPTS,"
    elif start < 0:
        prefix += f"adelay={round(-start*48000)}S:all=1,"
    if media is not None and media < length:
        prefix += f"atrim=duration={media:.6f},"
    return prefix+f"apad,atrim=duration={length:.6f},asetpts=PTS-STARTPTS[{label}]"


def command(folder, output, start=0., length=60., *, video=None, game=None, voice=None,
            audio_offset=None, testsrc=False, export_only=False):
    folder = Path(folder).resolve()
    meta = read_json(folder/"summary.json")
    if not all(math.isfinite(v) for v in (start,length)) or start < 0 or length <= 0:
        raise ValueError("样段起止时间错误")
    if length > 60 and not export_only:
        raise ValueError("本机只允许最长 60 秒样段。长片只能导出命令")
    if start+length > meta["duration"]+.001:
        raise ValueError("片段超过材料时长")
    if testsrc and (video or game):
        raise ValueError("占位样段不能混用原片")
    if not testsrc and (meta["mode"] != "录像" or not video or not game):
        raise ValueError("合成真片需要录像时间轴、原片和原声")
    media = min(length,max(0.,meta.get("recording_duration",meta["duration"])-start))
    if not testsrc and meta.get("duration_source") == "末条日志估计":
        raise ValueError("原片合成前请提供 --duration 或带 frame 的录像 JSON")
    if not testsrc and meta["timing_changes"]:
        raise ValueError("发现调速或步进指令，先核对正式录像")
    if not testsrc and (meta["outside"] or meta["unplaced"]):
        raise ValueError("存在片外操作或字幕放不下，请核对录制起止和片尾留白")
    if audio_offset is None:
        audio_offset = meta.get("audio_offset")
    if not testsrc and (audio_offset is None or not math.isfinite(audio_offset)):
        raise ValueError("请给出 --audio-offset（录音起始 Unix 秒减去录像起始 Unix 秒），同起点填 0")
    for p in [video,game,voice]:
        if p and not Path(p).is_file():
            raise FileNotFoundError(p)
    if not all((folder / name).is_file() for name in ("side.ass","marks.ass","voice.jsonl")):
        raise ValueError("请先生成每日材料")
    args = ["ffmpeg","-hide_banner","-nostdin","-n","-loglevel","warning","-filter_threads","1",
            "-filter_complex_threads","1","-threads","1"]
    if media==0:
        args += ["-f","lavfi","-i",f"color=c=0x101820:s=1600x900:r=30:d={length}",
                 "-f","lavfi","-t",str(length),"-i","anullsrc=r=48000:cl=stereo"]
    elif testsrc:
        args += ["-f","lavfi","-i",f"testsrc=size=1600x900:rate=30:duration={media}",
                 "-f","lavfi","-t",str(length),"-i","anullsrc=r=48000:cl=stereo"]
    else:
        args += ["-ss",str(start),"-t",str(media),"-i",str(Path(video).resolve()),"-i",str(Path(game).resolve())]
    if voice:
        args += ["-i",str(Path(voice).resolve())]
    # 画面不缩放、不裁切，字幕按原文件时间取值。滤镜只用 cwd 下的固定相对路径。
    tail = f"tpad=stop_mode=add:color=0x101820:stop_duration={length-media+.04:.6f}," if 0<media<length else ""
    video_graph = (f"[0:v]format=yuv420p,pad=1920:1080:0:90:color=0x101820,{tail}"
                   f"setpts=PTS-STARTPTS+{start:.6f}/TB,ass=side.ass,ass=marks.ass,setpts=PTS-STARTPTS[pic]")
    audio = [audio_filter(1,0 if testsrc or not media else start-audio_offset,length,"game",media or None)]
    if voice:
        audio += [audio_filter(2,start,length,"voice"),"[voice]asplit=2[trigger][speech]",
                  "[game][trigger]sidechaincompress=threshold=0.025:ratio=8:attack=12:release=350[bed]",
                  "[bed][speech]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.94:level=0:latency=1[mix]"]
    else:
        audio += ["[game]anull[mix]"]
    args += ["-filter_complex",";".join([video_graph]+audio),"-map","[pic]","-map","[mix]","-t",str(length),
             "-fps_mode","cfr","-r","30","-c:v","h264_nvenc","-preset","p4","-rc","vbr","-cq","20",
             "-maxrate","14M","-bufsize","28M","-g","60","-pix_fmt","yuv420p","-c:a","aac","-b:a","192k",
             "-movflags","+faststart",str(Path(output).resolve())]
    return args


def render(folder, output, export=None, **opts):
    cmd = command(folder,output,export_only=bool(export),**opts)
    if export:
        save(export,dict(cwd=str(Path(folder).resolve()),argv=cmd))
    else:
        subprocess.run(cmd,cwd=folder,check=True)
