"""원본 길찾기 영상에서 지름길 구간을 잘라 경로별 연속 영상을 만듭니다.

building_passages.json의 각 경로 clip.source_start~source_end 구간을 그대로 잘라
640x360 무음 MP4로 저장하고 경로의 video 항목에 연결합니다.
단계별 위치는 waypoint의 source_seconds - clip.source_start 초입니다.

사용법: python tools/make_passage_videos.py <원본 영상.mp4>  (ffmpeg 필요)
원본은 동국대학교 공식 채널 영상(youtube H4RunOoAoYI)이며 저장소에 넣지 않습니다.
"""

import json
import subprocess
import sys
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
PASSAGES = DATA / "building_passages.json"


def build(source, passage):
    clip = passage["clip"]
    relative = f"{Path(passage['waypoints'][0]['photo']).parent.as_posix()}/passages/{passage['id']}.mp4"
    output = DATA / relative
    output.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(clip["source_start"]), "-i", str(source),
                    "-t", str(round(clip["source_end"] - clip["source_start"], 2)),
                    "-vf", "scale=640:360,fps=25", "-an", "-c:v", "libx264", "-crf", "27",
                    "-preset", "slow", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output)],
                   check=True)
    return relative


def main():
    source = Path(sys.argv[1])
    data = json.loads(PASSAGES.read_text(encoding="utf-8"))
    for passage in data["passages"]:
        passage["video"] = build(source, passage)
        print(passage["id"], passage["video"])
    PASSAGES.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
