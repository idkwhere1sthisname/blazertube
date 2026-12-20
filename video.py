
from __future__ import print_function, annotations, division, with_statement

from flask import request, Response, redirect, send_file
import tempfile
import re
import subprocess
import time
import json
import yt_dlp
from pathlib import Path
from xml.etree import ElementTree as ET
import stat
import uuid
import colorama
from contextlib import contextmanager
import typing as t
import os

if os.name != "nt":
    import fcntl
else:
    import msvcrt

from shared import PARSER_KEEP_COMMENTS, CFG_NAMESPACE

base = Path(__file__).resolve().parent
config = base / "config.xml"

colorama.init(True)
Fore = colorama.Fore
Back = colorama.Back


@contextmanager
def VideoLock(vidCache: Path, videoId: str):
    lkdir = vidCache / "lk"
    lkdir.mkdir(parents=True, exist_ok=True)
    lkpath = lkdir / f"bt3ds_{videoId}.lck"

    with open(lkpath, "a+b") as f:
        if os.name != "nt":
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
        else:
            f.seek(0x00, os.SEEK_END)
            if f.tell() == 0:
                f.write(b"\x00")
                f.flush()
            f.seek(0x00)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)

        try:
            yield
        finally:
            if os.name != "nt":
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            else:
                f.seek(0x00)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)


class GetVideo:
    def __init__(self) -> None:
        self.debugmode = self.getIsDebugMode()
        self.cookies = self.initCookies()
        self.tempdir = Path(tempfile.gettempdir())
        self.videocache = self.tempdir / "vid_cache"

    def createviddir(self) -> None:
        fmtdir = str(self.videocache).replace("\\", "/")

        if not self.videocache.is_dir():
            self.videocache.mkdir(parents=True, exist_ok=True)
            if self.debugmode:
                print(
                    f"{Fore.GREEN}[vidcache]{Fore.RESET} "
                    f"video cache directory created (path: {fmtdir})"
                )
            else:
                print(
                    f"{Fore.GREEN}[vidcache]{Fore.RESET} "
                    "video cache directory created"
                )
        else:
            if self.debugmode:
                print(
                    f"{Fore.GREEN}[vidcache]{Fore.RESET} "
                    f"video cache directory already exists (path: {fmtdir})"
                )
            else:
                print(
                    f"{Fore.GREEN}[vidcache]{Fore.RESET} "
                    "video cache directory exists"
                )

    @staticmethod
    def getIsDebugMode() -> bool:
        if not config.is_file():
            return False

        parser = ET.XMLParser(target=PARSER_KEEP_COMMENTS())
        root = ET.parse(config, parser=parser).getroot()

        def safeget(name, default=None):
            elem = root.find(f"cfg:{name}", CFG_NAMESPACE)
            return elem.text if elem is not None else default

        debugmode = bool(
            safeget("debugging", "false").lower().strip() == "true"
        )
        return debugmode

    def cleanup(self) -> None:
        now = time.time()
        count = 0
        filettl = 86400
        filettl_days = filettl // 86400

        self.videocache.mkdir(parents=True, exist_ok=True)

        for name in self.videocache.iterdir():
            if not name.is_file():
                continue

            if (
                not (
                    name.name.endswith(".webm")
                    or name.name.endswith(".mp4")
                )
                or not name.name.startswith("bt3ds_")
            ):
                continue

            try:
                if now - name.stat().st_mtime >= filettl:
                    name.unlink()
                    count += 1
            except OSError:
                self.fixreadonly(name)

        print(
            "%s[cleanup]%s Deleted %s file%s older than %s day%s"
            % (
                Fore.MAGENTA,
                Fore.RESET,
                count,
                "" if abs(count) == 1 else "s",
                filettl_days,
                "" if abs(filettl_days) == 1 else "s",
            )
        )

    def completecleanup(self) -> None:
        count = 0
        self.videocache.mkdir(parents=True, exist_ok=True)

        for name in self.videocache.iterdir():
            if not name.is_file():
                continue

            if (
                not (
                    name.name.endswith(".webm")
                    or name.name.endswith(".mp4")
                )
                or not name.name.startswith("bt3ds_")
            ):
                continue

            try:
                name.unlink()
                count += 1
            except OSError:
                self.fixreadonly(name)

        print(
            "%s[cleanup]%s Deleted %s file%s"
            % (
                Fore.MAGENTA,
                Fore.RESET,
                count,
                "" if abs(count) == 1 else "s",
            )
        )

    @staticmethod
    def initCookies() -> Path | None:
        cookiesfile = base / "cookies.txt"
        if not cookiesfile.is_file():
            return None
        return cookiesfile

    @staticmethod
    def fixreadonly(path: Path) -> None:
        try:
            path.chmod(path.stat().st_mode | stat.S_IWRITE)
            path.unlink()
        except OSError:
            pass

    def fetchStream(
        self,
        lang: str,
        country: str,
        videoId: str,
        oauthToken: str | None = None,
        new3DS: bool = False,
    ) -> dict | None:
        url = f"https://www.youtube.com/watch?v={videoId}"

        verbose = self.debugmode
        quiet = no_warnings = not self.debugmode

        def extract(client: str) -> dict | None:
            request_fmt = (
                "92/91/18/best[height<=360]"
                if not new3DS and client == "web_safari"
                else "18/best[height<=360]"
            )

            ydl_opts = {
                "format": request_fmt,
                "source_address": "0.0.0.0",
                "quiet": quiet,
                "no_warnings": no_warnings,
                "verbose": verbose,
                "js_runtimes": {
                    "deno": {},
                    "node": {},
                },
                "extractor_args": {
                    "youtube": {
                        "player_client": [client],
                    }
                },
            }

            if self.cookies:
                ydl_opts["cookiefile"] = str(self.cookies)

            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)

            if not info:
                return None

            if info.get("url"):
                selected_format = info
            else:
                formats = info.get("formats", [])

                suitable_formats = [
                    fmt
                    for fmt in formats
                    if fmt.get("url")
                    and (
                        fmt.get("height") is None
                        or fmt.get("height") <= 360
                    )
                ]

                if not suitable_formats:
                    return None

                suitable_formats.sort(
                    key=lambda fmt: fmt.get("height") or 0,
                    reverse=True,
                )

                selected_format = suitable_formats[0]

            stream_url = selected_format.get("url")
            if not stream_url:
                return None

            headers = selected_format.get("http_headers")

            if not headers:
                headers = info.get("http_headers", {})

            return {
                "url": stream_url,
                "headers": headers or {},
            }

        clients = [
            "tv_samsung",
            "web",
            "web_safari",
            "web_embedded",
            "android",
            "ios",
            "android_vr",
            "vision_os",
            "tv",
            "tv_simply",
            "tv_downgraded",
            "mweb",
        ]

        for cl in clients:
            fmtclient = cl.upper().replace("_", " ")

            try:
                stream = extract(cl)

                if stream:
                    if self.debugmode:
                        print(
                            "%s[stream]%s %s (%s) client succeeded!"
                            % (
                                Fore.GREEN,
                                Fore.RESET,
                                fmtclient,
                                cl,
                            )
                        )
                    return stream

            except Exception as e:
                if self.debugmode:
                    print(
                        f"{Fore.RED}[stream]{Fore.RESET} "
                        f"{fmtclient} ({cl}) client failed:",
                        e,
                    )
                else:
                    print(
                        f"{Fore.RED}[stream]{Fore.RESET} "
                        f"{fmtclient} client failed. "
                        "This might happen sometimes."
                    )

                if cl == clients[-1]:
                    print(
                        f"{Fore.RED}[stream]{Fore.RESET} "
                        "every client failed. The video might be unavailable.\n"
                        f"{e}"
                    )

        return None

    def downloadVideo(
        self,
        videoId: str,
        destination: Path,
    ) -> Path | None:
        url = f"https://www.youtube.com/watch?v={videoId}"

        clients = [
            "tv_samsung",
            "web",
            "web_safari",
            "web_embedded",
            "android",
            "ios",
            "android_vr",
            "vision_os",
            "tv",
            "tv_simply",
            "tv_downgraded",
            "mweb",
        ]

        output_template = str(
            destination.with_name(destination.stem + ".%(ext)s")
        )

        for client in clients:
            try:
                ydl_opts = {
                    "format": "18/best[height<=360]",
                    "outtmpl": output_template,
                    "source_address": "0.0.0.0",
                    "quiet": not self.debugmode,
                    "no_warnings": not self.debugmode,
                    "verbose": self.debugmode,
                    "js_runtimes": {
                        "deno": {},
                        "node": {},
                    },
                    "extractor_args": {
                        "youtube": {
                            "player_client": [client],
                        }
                    },
                }

                if self.cookies:
                    ydl_opts["cookiefile"] = str(self.cookies)

                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.extract_info(url, download=True)

                downloaded = [
                    p
                    for p in destination.parent.glob(
                        destination.stem + ".*"
                    )
                    if p.is_file()
                    and not p.name.endswith((".part", ".ytdl"))
                ]

                if downloaded:
                    downloaded.sort(
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )

                    if self.debugmode:
                        print(
                            f"{Fore.GREEN}[download]{Fore.RESET} "
                            f"Downloaded video using {client}"
                        )

                    return downloaded[0]

            except Exception as e:
                if self.debugmode:
                    print(
                        f"{Fore.RED}[download]{Fore.RESET} "
                        f"{client} failed: {e}"
                    )

        return None

    def getVideoOrientation(
        self,
        source: Path | str,
        headers: dict | None = None,
    ) -> t.Literal["standard", "vertical"]:
        probe_cmd = [
            "ffprobe",
            "-hide_banner",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(source),
        ]

        try:
            result = subprocess.run(
                probe_cmd,
                capture_output=True,
                text=True,
                timeout=50,
            )

        except subprocess.TimeoutExpired:
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    "ffprobe timeout expired"
                )
            return "standard"

        except FileNotFoundError:
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    "ffprobe is not available or installed"
                )
            return "standard"

        if result.returncode != 0:
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    f"ffprobe error: {result.stderr}, "
                    f"(returned {result.returncode})"
                )
            return "standard"

        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    "ffprobe returned invalid JSON"
                )
            return "standard"

        streams = data.get("streams")

        if not streams:
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    "ffprobe returned no streams"
                )
            return "standard"

        width = streams[0].get("width")
        height = streams[0].get("height")

        if (
            not isinstance(width, int)
            or not isinstance(height, int)
            or width <= 0
            or height <= 0
        ):
            if self.debugmode:
                print(
                    f"{Fore.RED}[orientation]{Fore.RESET} "
                    f"invalid width or height ({width}x{height})"
                )
            return "standard"

        if self.debugmode:
            print(
                f"{Fore.BLUE}[orientation]{Fore.RESET} "
                f"got {width}x{height}"
            )

        return "vertical" if height > width else "standard"

    @staticmethod
    def getScale(
        orientation: t.Literal["vertical", "standard"],
        quality: t.Literal["tiny", "small"],
    ) -> str:
        if quality == "small":
            return (
                "scale=-2:240"
                if orientation == "vertical"
                else "scale=256:240"
            )

        return (
            "scale=-2:144"
            if orientation == "vertical"
            else "scale=160:144"
        )

    def sendFileRange(
        self,
        path: Path | str,
        mime: str = "video/mp4",
    ) -> Response:
        _actualpath = Path(path)
        file_size = _actualpath.stat().st_size

        range_header = request.headers.get("Range", None)
        unit = "bytes"
        headers = {"Accept-Ranges": "bytes"}

        if not range_header:
            resp = send_file(path, mimetype=mime)
            resp.headers["Content-Length"] = file_size
            resp.headers["Accept-Ranges"] = unit
            return resp

        match = re.match(r"bytes=(\d+)-(\d*)", range_header)

        if not match:
            return Response(status=416, headers=headers)

        start_str, end_str = match.groups()
        start = int(start_str)
        end = int(end_str) if end_str else file_size - 1

        if start >= file_size or end >= file_size or end < start:
            return Response(status=416, headers=headers)

        length = end - start + 1

        with open(path, "rb") as f:
            f.seek(start)
            data = f.read(length)

        resp = Response(
            data,
            status=206,
            mimetype=mime,
            direct_passthrough=True,
        )

        resp.headers.update(
            {
                **headers,
                "Content-Range": f"{unit} {start}-{end}/{file_size}",
                "Content-Length": str(length),
            }
        )

        if self.debugmode:
            print(
                f"{Fore.CYAN}[range]{Fore.RESET} "
                f"{unit} {start}-{end}/{file_size}"
            )

        return resp

    def fetchAndLoadStreamOnly_New3DSOnly(
        self,
        lang: str,
        country: str,
        videoId: str,
        quality: t.Literal["tiny", "small"] = "tiny",
    ) -> Response:
        self.cleanup()

        stream = self.fetchStream(
            lang,
            country,
            videoId,
            new3DS=True,
        )

        if not stream:
            return Response("Error fetching video stream", status=500)

        return redirect(stream["url"])

    def fetchAndLoadStreamOnly_DLEncode(
        self,
        lang: str,
        country: str,
        videoId: str,
        quality: t.Literal["tiny", "small"] = "tiny",
    ) -> Response:
        if quality not in ["tiny", "small"]:
            return Response("Invalid quality", status=400)

        smallpath = self.videocache / f"bt3ds_{videoId}_small.mp4"
        tinypath = self.videocache / f"bt3ds_{videoId}_tiny.mp4"

        targetpath = tinypath if quality == "tiny" else smallpath

        stderr = subprocess.PIPE
        stdout = subprocess.DEVNULL

        if self.debugmode:
            stdout = subprocess.PIPE

        with VideoLock(self.videocache, videoId):
            self.cleanup()

            if not targetpath.exists():

                # Create the 144p version from an existing 240p version.
                if quality == "tiny" and smallpath.exists():
                    if self.debugmode:
                        print(
                            f"{Fore.BLUE}[dl+encode]{Fore.RESET} "
                            "Encoding small (240p) video..."
                        )

                    tmpout = self.videocache / (
                        f"bt3ds_{videoId}_tiny."
                        f"{uuid.uuid4().hex}.tmp.mp4"
                    )

                    orientation = self.getVideoOrientation(smallpath)
                    scale = self.getScale(orientation, "tiny")

                    cmd = [
                        "ffmpeg",
                        "-y",
                        "-nostdin",
                        "-hide_banner",
                        "-i",
                        str(smallpath),
                        "-vf",
                        scale,
                        "-c:v",
                        "libx264",
                        "-profile:v",
                        "baseline",
                        "-level:v",
                        "3.0",
                        "-preset",
                        "veryfast",
                        "-b:v",
                        "120k",
                        "-pix_fmt",
                        "yuv420p",
                        "-c:a",
                        "copy",
                        "-movflags",
                        "+faststart",
                        "-g",
                        "30",
                        str(tmpout),
                    ]

                    try:
                        proc = subprocess.run(
                            cmd,
                            stdout=stdout,
                            stderr=stderr,
                            text=True,
                            timeout=240,
                        )

                        if self.debugmode:
                            print(
                                f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                f"stdout: {proc.stdout}"
                            )

                        if proc.returncode != 0:
                            if self.debugmode:
                                print(
                                    f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                    f"stderr: {proc.stderr}"
                                )
                                print(
                                    f"{Fore.RED}[dl+encode]{Fore.RESET} "
                                    "error encoding tiny video (144p)"
                                )

                            return Response(
                                "Error encoding TINY (144p) video",
                                status=500,
                            )

                        tmpout.replace(tinypath)

                    except subprocess.TimeoutExpired:
                        print(
                            f"{Fore.RED}[dl+encode]{Fore.RESET} "
                            "timed out while encoding tiny video (144p)"
                        )
                        return Response(
                            "error encoding TINY (144p) video",
                            status=500,
                        )

                    finally:
                        if tmpout.exists():
                            try:
                                tmpout.unlink()
                            except OSError:
                                self.fixreadonly(tmpout)

                else:
                    # Download the source video locally with yt-dlp.
                    if self.debugmode:
                        print(
                            f"{Fore.BLUE}[dl+encode]{Fore.RESET} "
                            "Downloading video locally..."
                        )

                    download_target = self.videocache / (
                        f"bt3ds_{videoId}_source_{uuid.uuid4().hex}"
                    )

                    downloaded_path = self.downloadVideo(
                        videoId,
                        download_target,
                    )

                    if not downloaded_path:
                        return Response(
                            "Error downloading video",
                            status=500,
                        )

                    tmp_small = self.videocache / (
                        f"bt3ds_{videoId}_small."
                        f"{uuid.uuid4().hex}.tmp.mp4"
                    )

                    try:
                        orientation = self.getVideoOrientation(
                            downloaded_path
                        )

                        scale = self.getScale(orientation, "small")

                        cmd = [
                            "ffmpeg",
                            "-y",
                            "-nostdin",
                            "-hide_banner",
                            "-i",
                            str(downloaded_path),
                            "-c:v",
                            "libx264",
                            "-vf",
                            scale,
                            "-profile:v",
                            "baseline",
                            "-level:v",
                            "3.0",
                            "-preset",
                            "veryfast",
                            "-b:v",
                            "200k",
                            "-pix_fmt",
                            "yuv420p",
                            "-c:a",
                            "aac",
                            "-b:a",
                            "96k",
                            "-movflags",
                            "+faststart",
                            "-g",
                            "30",
                            str(tmp_small),
                        ]

                        proc = subprocess.run(
                            cmd,
                            stdout=stdout,
                            stderr=stderr,
                            text=True,
                            timeout=240,
                        )

                        if self.debugmode:
                            print(
                                f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                f"stdout: {proc.stdout}"
                            )

                        if proc.returncode != 0:
                            if self.debugmode:
                                print(
                                    f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                    f"stderr: {proc.stderr}"
                                )
                                print(
                                    f"{Fore.RED}[dl+encode]{Fore.RESET} "
                                    "error encoding small video (240p)"
                                )

                            return Response(
                                "Error encoding SMALL (240p) video",
                                status=500,
                            )

                        tmp_small.replace(smallpath)

                    except subprocess.TimeoutExpired:
                        print(
                            f"{Fore.RED}[dl+encode]{Fore.RESET} "
                            "timed out while encoding small video"
                        )
                        return Response(
                            "Error encoding SMALL (240p) video",
                            status=500,
                        )

                    finally:
                        if tmp_small.exists():
                            try:
                                tmp_small.unlink()
                            except OSError:
                                self.fixreadonly(tmp_small)

                        if downloaded_path and downloaded_path.exists():
                            try:
                                downloaded_path.unlink()
                            except OSError:
                                self.fixreadonly(downloaded_path)

                    # Generate the 144p version if requested.
                    if quality == "tiny":
                        if self.debugmode:
                            print(
                                f"{Fore.BLUE}[dl+encode]{Fore.RESET} "
                                "Encoding tiny (144p) video from small (240p) video..."
                            )

                        tmp_tiny = self.videocache / (
                            f"bt3ds_{videoId}_tiny."
                            f"{uuid.uuid4().hex}.tmp.mp4"
                        )

                        orientation = self.getVideoOrientation(smallpath)
                        scale = self.getScale(orientation, "tiny")

                        cmd = [
                            "ffmpeg",
                            "-y",
                            "-nostdin",
                            "-hide_banner",
                            "-i",
                            str(smallpath),
                            "-vf",
                            scale,
                            "-c:v",
                            "libx264",
                            "-profile:v",
                            "baseline",
                            "-level:v",
                            "3.0",
                            "-preset",
                            "veryfast",
                            "-b:v",
                            "120k",
                            "-pix_fmt",
                            "yuv420p",
                            "-c:a",
                            "copy",
                            "-movflags",
                            "+faststart",
                            "-g",
                            "30",
                            str(tmp_tiny),
                        ]

                        try:
                            proc = subprocess.run(
                                cmd,
                                stdout=stdout,
                                stderr=stderr,
                                text=True,
                                timeout=240,
                            )

                            if self.debugmode:
                                print(
                                    f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                    f"stdout: {proc.stdout}"
                                )

                            if proc.returncode != 0:
                                if self.debugmode:
                                    print(
                                        f"{Fore.YELLOW}[ffmpeg]{Fore.RESET} "
                                        f"stderr: {proc.stderr}"
                                    )
                                    print(
                                        f"{Fore.RED}[dl+encode]{Fore.RESET} "
                                        "error encoding tiny (144p) video"
                                    )

                                return Response(
                                    "Error encoding TINY (144p) video",
                                    status=500,
                                )

                            tmp_tiny.replace(tinypath)

                        except subprocess.TimeoutExpired:
                            print(
                                f"{Fore.RED}[dl+encode]{Fore.RESET} "
                                "timed out while encoding tiny video"
                            )
                            return Response(
                                "Error encoding TINY (144p) video",
                                status=500,
                            )

                        finally:
                            if tmp_tiny.exists():
                                try:
                                    tmp_tiny.unlink()
                                except OSError:
                                    self.fixreadonly(tmp_tiny)

        if targetpath.exists():
            print(
                f"{Fore.BLUE}[dl+encode]{Fore.RESET} "
                "Done! returning Range..."
            )
            return self.sendFileRange(targetpath, mime="video/mp4")

        return Response("Error encoding video", status=500)

    def getVideo(
        self,
        videoId: str,
        country: str,
        lang: str,
        quality: t.Literal["tiny", "small"],
        model: t.Literal["3ds", "new3ds", "unk"] = "unk",
        vendor: t.Literal["NINTENDO", "UNKNOWN"] = "UNKNOWN",
    ) -> Response:
        vendors = ["NINTENDO"]
        models = ["3ds", "new3ds"]

        if vendor in vendors and model in models:
            if model == "new3ds":
                return self.fetchAndLoadStreamOnly_New3DSOnly(
                    lang,
                    country,
                    videoId,
                    quality,
                )

            if model == "3ds":
                return self.fetchAndLoadStreamOnly_DLEncode(
                    lang,
                    country,
                    videoId,
                    quality,
                )

        return self.fetchAndLoadStreamOnly_New3DSOnly(
            lang,
            country,
            videoId,
            quality,
        )
