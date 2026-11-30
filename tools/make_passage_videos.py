"""building_passages.json의 단계별 사진을 이어 붙여 경로별 슬라이드 영상을 만듭니다.

각 사진은 STEP_SECONDS초씩 같은 길이로 들어가므로, 단계 i~j 구간은
영상의 i*STEP_SECONDS초부터 (j+1)*STEP_SECONDS초까지입니다.

사용법: python tools/make_passage_videos.py  (ffmpeg 필요)
"""

import json
import subprocess
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "data"
PASSAGES = DATA / "building_passages.json"
STEP_SECONDS = 2.4  # 25fps에서 정확히 60프레임이 되어 단계 시작 시각이 밀리지 않습니다.
FADE_SECONDS = 0.3


def build(passage):
    photos = [DATA / point["photo"] for point in passage["waypoints"]]
    relative = f"{Path(passage['waypoints'][0]['photo']).parent.as_posix()}/passages/{passage['id']}.mp4"
    output = DATA / relative
    output.parent.mkdir(parents=True, exist_ok=True)
    inputs = []
    for photo in photos:
        inputs += ["-loop", "1", "-t", str(STEP_SECONDS), "-i", str(photo)]
    chains = [f"[{i}:v]scale=640:360,setsar=1,fps=25,trim=duration={STEP_SECONDS},setpts=PTS-STARTPTS,fade=t=in:st=0:d={FADE_SECONDS}[v{i}]"
              for i in range(len(photos))]
    joined = "".join(f"[v{i}]" for i in range(len(photos)))
    graph = ";".join(chains) + f";{joined}concat=n={len(photos)}:v=1:a=0,format=yuv420p[out]"
    subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", graph, "-map", "[out]",
                    "-c:v", "libx264", "-crf", "28", "-preset", "slow", "-movflags", "+faststart",
                    str(output)], check=True)
    return relative


def main():
    data = json.loads(PASSAGES.read_text(encoding="utf-8"))
    data["video_step_seconds"] = STEP_SECONDS
    for passage in data["passages"]:
        passage["video"] = build(passage)
        print(passage["id"], passage["video"])
    PASSAGES.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
