#!/usr/bin/env python3
"""
通用课程录屏预处理引擎 (engine/preprocess.py)

所有课程专属参数（语言、Whisper 模型、学科术语 initial_prompt、抽帧间隔、片尾兜底偏移）
默认自动从项目根目录 `course.yaml` 读取，也支持通过命令行参数临时覆盖。

目录规范：
  - 输入视频：videos/<视频名>.<ext>（也支持命令行直接传单个或多个视频路径）
  - 音频输出：audio_batch/<视频名>.mp3（16kHz 单声道 32k mp3）
  - 板书抽帧：frames/<视频名>/MMmSSs.jpg（原分辨率不裁切，-q:v 2，并发抽帧 + 片尾兜底补抽）
  - 语音转写：transcripts/<视频名>.txt（mlx-whisper 输出，带 [MM:SS] 时间戳）

用法示例：
  .venv/bin/python engine/preprocess.py
  .venv/bin/python engine/preprocess.py "videos/第01讲.mp4"
  .venv/bin/python engine/preprocess.py --interval 90 --frame-workers 6
  .venv/bin/python engine/preprocess.py --skip-whisper
  HF_ENDPOINT=https://hf-mirror.com .venv/bin/python engine/preprocess.py
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ENGINE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = ENGINE_DIR.parent
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import config_loader  # noqa: E402

VIDEOS_DIR = PROJECT_ROOT / "videos"
AUDIO_DIR = PROJECT_ROOT / "audio_batch"
FRAMES_DIR = PROJECT_ROOT / "frames"
TRANSCRIPTS_DIR = PROJECT_ROOT / "transcripts"

VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".flv",
    ".webm",
    ".m4v",
    ".ts",
    ".wmv",
}


def find_binary(name: str) -> str | None:
    """查找可执行文件，自动兼容 macOS / Linux 常见安装路径。"""
    found = shutil.which(name)
    if found:
        return found

    candidate_dirs = [
        Path.home() / ".local" / "bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/usr/bin"),
    ]
    for directory in candidate_dirs:
        candidate = directory / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def ensure_ffmpeg() -> tuple[str, str]:
    """确保 ffmpeg / ffprobe 可用，并将所在目录写入 PATH 供 mlx-whisper 内部调用。"""
    ffmpeg_bin = find_binary("ffmpeg")
    ffprobe_bin = find_binary("ffprobe")
    if not ffmpeg_bin or not ffprobe_bin:
        missing = [n for n, p in [("ffmpeg", ffmpeg_bin), ("ffprobe", ffprobe_bin)] if not p]
        raise RuntimeError(
            f"未找到 {', '.join(missing)}（已检查 PATH、~/.local/bin、/opt/homebrew/bin、/usr/local/bin）。"
        )

    for binary in (ffmpeg_bin, ffprobe_bin):
        bin_dir = str(Path(binary).parent)
        current_paths = os.environ.get("PATH", "").split(os.pathsep) if os.environ.get("PATH") else []
        if bin_dir not in current_paths:
            os.environ["PATH"] = (
                f"{bin_dir}{os.pathsep}{os.environ['PATH']}" if os.environ.get("PATH") else bin_dir
            )

    return ffmpeg_bin, ffprobe_bin


def resolve_video_paths(video_args: list[str]) -> list[Path]:
    """解析待处理视频列表：传参则处理指定视频，不传则处理 videos/ 下全部视频。"""
    if not video_args:
        if not VIDEOS_DIR.is_dir():
            raise FileNotFoundError(f"视频目录不存在：{VIDEOS_DIR}")
        videos = sorted(
            p.resolve()
            for p in VIDEOS_DIR.iterdir()
            if p.is_file()
            and not p.name.startswith(".")
            and p.suffix.lower() in VIDEO_EXTENSIONS
        )
        if not videos:
            raise FileNotFoundError(f"{VIDEOS_DIR} 目录下没有找到视频文件。")
        return videos

    resolved: list[Path] = []
    for raw in video_args:
        direct = Path(raw).expanduser()
        if direct.is_file():
            resolved.append(direct.resolve())
            continue
        in_videos = VIDEOS_DIR / raw
        if in_videos.is_file():
            resolved.append(in_videos.resolve())
            continue
        raise FileNotFoundError(f"找不到视频文件：{raw}（也未在 {VIDEOS_DIR} 中找到）")
    return resolved


def get_video_duration(video_path: Path, ffprobe_bin: str) -> float:
    """使用 ffprobe 获取视频总时长（秒）。"""
    queries = [
        [
            ffprobe_bin,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
        [
            ffprobe_bin,
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(video_path),
        ],
    ]
    for cmd in queries:
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode == 0:
            lines = proc.stdout.strip().splitlines()
            if lines:
                try:
                    duration = float(lines[0].strip())
                    if duration > 0:
                        return duration
                except ValueError:
                    continue
    raise RuntimeError(f"无法读取视频时长，请确认文件完整：{video_path}")


def format_mm_ss(seconds: float) -> str:
    total_sec = max(0, int(seconds))
    mins, secs = divmod(total_sec, 60)
    return f"{mins:02d}:{secs:02d}"


def format_frame_name(seconds: int) -> str:
    mins, secs = divmod(max(0, seconds), 60)
    return f"{mins:02d}m{secs:02d}s.jpg"


def is_valid_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def display_path(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def extract_audio_mp3(
    video_path: Path,
    audio_path: Path,
    ffmpeg_bin: str,
    force: bool = False,
    verbose: bool = False,
) -> Path:
    """提取 16kHz 单声道 32k mp3 到 audio_batch/<视频名>.mp3（支持断点续跑）。"""
    audio_path.parent.mkdir(parents=True, exist_ok=True)
    if not force and is_valid_file(audio_path):
        print(f"  [音频] 已存在，自动跳过：{display_path(audio_path)}")
        return audio_path

    tmp_mp3 = audio_path.with_name(f".{audio_path.name}.tmp.mp3")
    loglevel = "warning" if verbose else "error"
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        loglevel,
        "-y",
        "-i",
        str(video_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "libmp3lame",
        "-b:a",
        "32k",
        str(tmp_mp3),
    ]

    print(f"  [音频] 正在提取 16kHz 单声道 32k MP3 -> {display_path(audio_path)}")
    try:
        proc = subprocess.run(cmd, capture_output=not verbose, text=True)
        if proc.returncode != 0 or not is_valid_file(tmp_mp3):
            err_msg = (proc.stderr or "").strip()
            raise RuntimeError(f"音频提取失败：{err_msg}")
        tmp_mp3.replace(audio_path)
    except BaseException:
        if tmp_mp3.exists():
            tmp_mp3.unlink()
        raise

    size_mb = audio_path.stat().st_size / (1024 * 1024)
    print(f"  [音频] 完成（{size_mb:.2f} MB）")
    return audio_path


def _extract_single_frame(
    ffmpeg_bin: str,
    video_path: Path,
    t: int,
    out_jpg: Path,
    loglevel: str,
    verbose: bool,
) -> str:
    tmp_jpg = out_jpg.with_name(f".{out_jpg.name}.{os.getpid()}.tmp.jpg")
    cmd = [
        ffmpeg_bin,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        loglevel,
        "-y",
        "-ss",
        str(t),
        "-i",
        str(video_path),
        "-frames:v",
        "1",
        "-update",
        "1",
        "-q:v",
        "2",
        str(tmp_jpg),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=not verbose, text=True)
        if proc.returncode != 0:
            err_msg = (proc.stderr or "").strip()
            raise RuntimeError(f"抽取 {out_jpg.name} 失败：{err_msg}")
        if is_valid_file(tmp_jpg):
            tmp_jpg.replace(out_jpg)
            return "created"
        if tmp_jpg.exists():
            tmp_jpg.unlink()
        return "eof"
    except BaseException:
        if tmp_jpg.exists():
            tmp_jpg.unlink()
        raise


def extract_frames(
    video_path: Path,
    frames_dir: Path,
    interval: int,
    tail_offsets: tuple[int, ...],
    duration: float,
    ffmpeg_bin: str,
    frame_workers: int = 4,
    force: bool = False,
    verbose: bool = False,
) -> tuple[int, int]:
    """按原分辨率、-q:v 2 画质每隔 interval 秒抽帧，并强制补抽片尾兜底帧（支持并发与断点续跑）。"""
    if interval <= 0:
        raise ValueError("--interval 必须为正整数（秒）")

    frames_dir.mkdir(parents=True, exist_ok=True)
    ts_set: set[int] = {0}
    ts = interval
    while ts < duration - 0.1:
        ts_set.add(ts)
        ts += interval

    total_int_sec = int(duration)
    for offset in tail_offsets:
        tail_ts = total_int_sec - int(offset)
        if 0 < tail_ts < duration - 0.1:
            ts_set.add(tail_ts)

    timestamps = sorted(ts_set)
    total = len(timestamps)
    skipped = 0
    created = 0
    loglevel = "warning" if verbose else "error"

    offset_str = "/".join(f"{int(o)}s" for o in tail_offsets) if tail_offsets else "无"
    print(
        f"  [抽帧] 间隔 {interval}s + 片尾兜底(倒数 {offset_str})，"
        f"原分辨率 -q:v 2，目标 {total} 张 -> {display_path(frames_dir)}/"
    )

    pending_jobs: list[tuple[int, Path]] = []
    for t in timestamps:
        out_jpg = frames_dir / format_frame_name(t)
        if not force and is_valid_file(out_jpg):
            skipped += 1
        else:
            pending_jobs.append((t, out_jpg))

    if pending_jobs:
        workers = max(1, min(frame_workers, len(pending_jobs)))
        if workers == 1:
            for t, out_jpg in pending_jobs:
                status = _extract_single_frame(ffmpeg_bin, video_path, t, out_jpg, loglevel, verbose)
                if status == "created":
                    created += 1
                    if verbose:
                        print(f"    已保存 {out_jpg.name}")
                else:
                    print(f"    跳过 {out_jpg.name}（已到达视频实际结尾）")
        else:
            with ThreadPoolExecutor(max_workers=workers) as ex:
                fut_map = {
                    ex.submit(_extract_single_frame, ffmpeg_bin, video_path, t, out_jpg, loglevel, verbose): out_jpg
                    for t, out_jpg in pending_jobs
                }
                for fut in as_completed(fut_map):
                    out_jpg = fut_map[fut]
                    status = fut.result()
                    if status == "created":
                        created += 1
                        if verbose:
                            print(f"    已保存 {out_jpg.name}")
                    else:
                        print(f"    跳过 {out_jpg.name}（已到达视频实际结尾）")

    print(f"  [抽帧] 完成：新生成 {created} 张，跳过已存在 {skipped} 张")
    return created, skipped


def transcribe_audio(
    audio_path: Path,
    transcript_path: Path,
    model: str,
    language: str | None,
    prompt: str,
    force: bool = False,
    verbose: bool = False,
) -> bool:
    """使用 mlx-whisper 转写为带 [MM:SS] 时间戳的逐字稿（支持断点续跑）。"""
    transcript_path.parent.mkdir(parents=True, exist_ok=True)
    if not force and is_valid_file(transcript_path):
        print(f"  [转写] 已存在，自动跳过：{display_path(transcript_path)}")
        return False

    try:
        import mlx_whisper
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "未安装 mlx-whisper。请使用项目虚拟环境运行（如 .venv/bin/python engine/preprocess.py），"
            "或安装：pip install mlx-whisper"
        ) from exc

    lang_arg = None if (not language or language.lower() == "auto") else language
    print(f"  [转写] 正在调用 mlx-whisper（模型：{model}，语言：{lang_arg or 'auto'}）...")
    t0 = time.time()
    result = mlx_whisper.transcribe(
        str(audio_path),
        path_or_hf_repo=model,
        language=lang_arg,
        task="transcribe",
        condition_on_previous_text=False,
        initial_prompt=prompt.strip() or None,
        no_speech_threshold=0.6,
        compression_ratio_threshold=2.4,
        verbose=True if verbose else False,
    )

    lines: list[str] = []
    for seg in result.get("segments", []):
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        start = float(seg.get("start", 0.0))
        lines.append(f"[{format_mm_ss(start)}] {text}")

    tmp_txt = transcript_path.with_name(f".{transcript_path.name}.tmp")
    try:
        tmp_txt.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
        tmp_txt.replace(transcript_path)
    except BaseException:
        if tmp_txt.exists():
            tmp_txt.unlink()
        raise

    elapsed = time.time() - t0
    print(
        f"  [转写] 完成：共 {len(lines)} 行，耗时 {elapsed:.1f}s -> "
        f"{display_path(transcript_path)}"
    )
    return True


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="通用课程录屏预处理：读取 course.yaml，提取 MP3 音频 + 并发抽帧板书图 + mlx-whisper 转写。"
    )
    parser.add_argument(
        "videos",
        nargs="*",
        help="指定单个或多个视频路径/文件名；不传则默认处理 videos/ 下全部视频",
    )
    parser.add_argument("--config", type=str, default=None, help="指定配置文件路径（默认读取根目录 course.yaml）")
    parser.add_argument("--interval", type=int, default=None, help="覆盖配置中的板书抽帧间隔（秒）")
    parser.add_argument("--frame-workers", type=int, default=4, help="单视频并发抽帧线程数（默认 4）")
    parser.add_argument("--skip-whisper", action="store_true", help="跳过语音转写，仅提取音频与抽帧")
    parser.add_argument("--model", type=str, default=None, help="覆盖配置中的 mlx-whisper 模型名称/路径")
    parser.add_argument("--language", type=str, default=None, help="覆盖配置中的转写语言（zh / en / auto）")
    parser.add_argument("--prompt", type=str, default=None, help="覆盖配置中的 Whisper 学科术语提示词")
    parser.add_argument("--force", action="store_true", help="强制覆盖已有音频、截图和逐字稿")
    parser.add_argument("--verbose", action="store_true", help="输出详细日志")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    t_all = time.time()
    try:
        try:
            cfg = config_loader.load_config(PROJECT_ROOT, args.config)
            print(f"已加载课程配置：{cfg['course']['title']}（{display_path(Path(cfg['_config_path']))}）")
        except FileNotFoundError:
            if args.config or not args.skip_whisper:
                raise
            cfg = config_loader.DEFAULT_CONFIG
            print("提示：未检测到 course.yaml，已使用默认参数执行仅音频/抽帧模式。")

        asr_cfg = cfg["asr"]
        interval = args.interval if args.interval is not None else int(asr_cfg.get("frame_interval", 120))
        tail_offsets = tuple(int(x) for x in asr_cfg.get("tail_fallback_offsets", [30, 15, 5]))
        model = args.model if args.model is not None else str(asr_cfg.get("model", "mlx-community/whisper-large-v3-turbo"))
        language = args.language if args.language is not None else str(asr_cfg.get("language", "zh"))
        prompt = args.prompt if args.prompt is not None else str(asr_cfg.get("initial_prompt", ""))

        # macOS 长时间批量转写时自动防空闲休眠（随主进程退出自动释放）
        if sys.platform == "darwin" and not args.skip_whisper and shutil.which("caffeinate"):
            try:
                subprocess.Popen(
                    ["caffeinate", "-i", "-w", str(os.getpid())],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
            except OSError:
                pass

        ffmpeg_bin, ffprobe_bin = ensure_ffmpeg()
        video_paths = resolve_video_paths(args.videos)
        total_videos = len(video_paths)
        print(f"检测到 {total_videos} 个待处理视频（ffmpeg: {ffmpeg_bin}）")

        for idx, video_path in enumerate(video_paths, start=1):
            stem = video_path.stem
            duration = get_video_duration(video_path, ffprobe_bin)
            print(f"\n[{idx}/{total_videos}] {video_path.name}（时长 {format_mm_ss(duration)}）")

            audio_path = AUDIO_DIR / f"{stem}.mp3"
            frames_dir = FRAMES_DIR / stem
            transcript_path = TRANSCRIPTS_DIR / f"{stem}.txt"

            extract_audio_mp3(
                video_path=video_path,
                audio_path=audio_path,
                ffmpeg_bin=ffmpeg_bin,
                force=args.force,
                verbose=args.verbose,
            )
            extract_frames(
                video_path=video_path,
                frames_dir=frames_dir,
                interval=interval,
                tail_offsets=tail_offsets,
                duration=duration,
                ffmpeg_bin=ffmpeg_bin,
                frame_workers=args.frame_workers,
                force=args.force,
                verbose=args.verbose,
            )
            if args.skip_whisper:
                print("  [转写] 已指定 --skip-whisper，跳过语音转写")
            else:
                transcribe_audio(
                    audio_path=audio_path,
                    transcript_path=transcript_path,
                    model=model,
                    language=language,
                    prompt=prompt,
                    force=args.force,
                    verbose=args.verbose,
                )

        print(f"\n全部处理完成！总耗时 {time.time() - t_all:.1f}s。")
        return 0

    except KeyboardInterrupt:
        print("\n已手动中断（已完成的文件会保留，下次运行可自动断点续跑）。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"\n错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
