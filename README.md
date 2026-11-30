# 동국길잡이 개발 시작

동국대학교 서울캠퍼스 시설 검색과 건물 간 길찾기 프로젝트입니다. 기획서는 [동국길잡이](docs/동국길잡이.md)에서 확인할 수 있습니다.

## 1. 개발 환경

- Python 3.12
- `uv`로 Python 버전과 가상환경, 패키지 관리
- FastAPI 서버, NetworkX 경로 계산, pytest 계약 테스트
- 모델/API 키는 대화형 검색을 구현하는 단계에서 추가

### 최초 설정 (PowerShell)

```powershell
cd "C:\gteam"
$env:UV_CACHE_DIR = Join-Path $PWD ".uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD ".python-install"
uv python install 3.12
uv sync --python 3.12 --extra dev
```

### 검증

```powershell
cd "C:\gteam"
$env:UV_CACHE_DIR = Join-Path $PWD ".uv-cache"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $PWD ".python-install"
uv run pytest
```

`uv` 명령이 없으면 먼저 `winget install --id=astral-sh.uv -e`로 설치합니다. `.python-install`, `.venv`, `.uv-cache`는 이 노트북 전용이라 Git에 포함하지 않습니다.

## 2. 첫 개발 작업 범위

첫 단계는 화면/API 구현이 아니라 JSON 입력 계약과 그 계약을 확인하는 테스트입니다.

- `data/buildings.json`: 명진관 10건과 본관 15건의 시설 위치, 층, 검색 표현을 보관합니다. 각 시설의 source_refs는 data/sources.json의 학교 자료를 가리킵니다.
- `data/campus_graph.json`: 실제 연결을 답사·출처 확인하기 전까지 엣지를 비워 둡니다.
- `tests/fixtures/campus_graph_directional.json`: 테스트 전용 A·B·C 건물, 양방향 엣지 2개, 정방향 승인 조합 1개를 둡니다.
- `intent`와 `pending_slot`을 함께 저장하는 모호 후보 선택 테스트 케이스를 둡니다.
- `문이과대학 학사운영실`은 캠퍼스맵 원문 표기입니다. 검색 이름은 두 단과대학의 안내에 따라 문과‧이과대학 학사운영실로 등록했습니다.

## 3. 다음 단계

1. 명진관·본관 자료 대조 완료 (2026-11-30).
2. 시설 조회 API와 목록 화면을 구현합니다.
3. 현장에서 확인한 보행 연결만 실제 그래프에 등록합니다.
4. 자연어 의도 분류와 후보 선택 후 대화를 연결합니다.
5. Leaflet 지도와 검수된 경로 형상을 표시합니다.

테스트용 A/B/C의 거리와 엣지는 가상 값이며 동국대학교 실제 경로가 아닙니다.

## 공식 캠퍼스맵 갱신

프로젝트 루트에서 다음 명령을 실행하면 학교 홈페이지가 현재 목록에 표시하는 건물·장소와 편의시설의 상세 카드를 다시 읽습니다.

```powershell
.\.venv\Scripts\python.exe tools\sync_campus_map.py
```

수집 결과는 `data/campus_map_snapshot.json`에 저장됩니다. 각 카드에는 학교 ID, 표시 번호, 분류, 좌표, 상세 안내, 사진 링크, 출처 URL이 있습니다. 층·운영시간 등은 학교가 기재한 카드 본문에서 확인할 수 있습니다. 목록 건수와 상세 응답의 ID가 일치하고 모든 카드를 읽은 뒤 파일을 교체합니다. 시설 검색용으로 검수한 항목은 `data/buildings.json`에서 관리합니다.

## 시설 검색 실행

```powershell
cd C:\gteam
.\.venv\Scripts\python.exe -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port 8000
```

브라우저에서 http://127.0.0.1:8000 을 엽니다. 출력을 검색하면 검수한 시설 위치와 학교 캠퍼스맵 카드를 볼 수 있습니다. 건물 필터는 층별 자료를 정리한 명진관과 본관에 적용됩니다.

### 채팅과 카카오맵

채팅에서는 시설 이름과 등록된 검색 표현을 문장에서 찾아 위치를 안내합니다. 내장 지도는 Kakao Developers의 JavaScript 키 설정에서 `http://127.0.0.1:8000`을 JavaScript SDK 도메인에 추가하고, `C:\gteam\.env`에 `KAKAO_JAVASCRIPT_KEY`를 넣은 뒤 아래와 같이 실행합니다.

```powershell
.\.venv\Scripts\python.exe -m uvicorn dongguk_guide.app:app --host 127.0.0.1 --port 8000 --env-file .env
```

학교 카드의 좌표는 시설 핀을, 검수한 층별 결과의 좌표는 건물 핀을 표시합니다.
