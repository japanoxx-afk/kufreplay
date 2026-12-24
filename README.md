# kufreplay

Kingdom Under Fire: War of Heroes(Steam) 리플레이 런처입니다. 현재 버전은 0.3.2입니다.

## 할 수 있는 일

- Steam으로 게임을 실행하고 경기를 기록합니다.
- 리플레이를 검색하고, 재생하고, 영구저장합니다. 예전 `.kufreplay`는 초반 5분 빌드오더도 볼 수 있습니다.
- 사람끼리 한 멀티플레이 경기를 [RTS Arena](https://akansas.synology.me)로 자동 전송합니다.
- 에러 리포트를 내용 확인 후 RTS Arena로 전송합니다. 전송하지 못하면 파일로 저장합니다.

## 게임 버전에 따른 차이

| | 32비트 게임 (이전 버전) | 64비트 게임 (2026년 12월 업데이트 이후) |
|---|---|---|
| 기록 방법 | 런처의 기록 엔진 | 게임의 공식 리플레이 기능 |
| 파일 | `.kufreplay` | `.kufrpl` |
| 재생 | 런처 관전자 모드 (실험용) | 게임 공식 재생 (`-replay`) |
| RTS Arena 전송 | 지원 | 지원 (사이트 0.9.2 이상) |

64비트 게임에서는 예전 `.kufreplay`를 재생할 수 없습니다. 게임 실행 버튼을 누르면 `res\kufmain.ini`의 `[application] replay` 값을 1로 바꾸고, 처음 한 번 원본을 `%LOCALAPPDATA%\KUFReplay\Backup`에 복사합니다. 설정에서 끌 수 있습니다. 게임 실행 파일은 수정하지 않습니다.

`.kufrpl` 형식 2의 구조는 게임 1.5의 실제 싱글플레이 파일과 관전한 멀티플레이 파일로 확인했습니다. 컴퓨터가 낀 멀티플레이 파일은 아직 확인하지 못했습니다. 모든 참가자가 사람이고 이름을 읽을 수 있을 때만 전송하며, 조금이라도 불확실하면 파일을 그대로 두고 전송하지 않습니다. 관전만 한 경기도 저장하고 전송하며, 관전자는 플레이어로 표시하지 않습니다.

## 컴퓨터가 있는 경기

- 싱글플레이와 컴퓨터가 한 명이라도 있는 멀티플레이는 `.kufreplay`로 저장하지 않고 전송하지 않습니다.
- 잘못 판정했을 때를 위해 원본 기록만 최근 3개까지 `CaptureInbox`에 `.skipped`로 남깁니다.
- 참가자 정보가 없는 기록과 다른 사람에게서 가져온 파일도 자동으로 보내지 않습니다.
- 64비트 게임의 공식 기록은 게임이 직접 만듭니다. 런처가 켜져 있으면 컴퓨터가 있는 새 경기를 게임의 목록에서 빼서 `Skipped`에 최근 20개까지 보관합니다. 이 런처를 처음 켜기 전의 파일은 옮기지 않으며, 설정에서 끌 수 있습니다.

## 저장 위치

`%LOCALAPPDATA%\KUFReplay`에 저장하므로 런처를 옮기거나 업데이트해도 유지됩니다.

| 위치 | 내용 |
|---|---|
| `Replays` | `.kufreplay` 파일 |
| `settings.json` | 설정. `arena_site`로 사이트 주소(https), `native_folder`로 공식 리플레이 폴더를 지정할 수 있습니다 |
| `arena-uploads.json` | 전송 결과 |
| `Skipped` | 컴퓨터가 있어 목록에서 뺀 공식 리플레이 |
| `Errors` | 로그, 진단 폴더와 ZIP, 전송하지 못한 리포트 |

에러 리포트에는 런처·게임·Windows 버전, 최근 로그, 기록 파일 이름 목록이 들어갑니다. Windows 사용자 이름은 가리지만 로그에 플레이어 이름이 있을 수 있습니다. 리플레이는 직접 첨부를 켰을 때만 보냅니다.

## 에러코드

| 코드 | 뜻 |
|---|---|
| GB01 | 지원하지 않는 32비트 게임 빌드 |
| GB02 | 64비트 게임이라 32비트 기록 엔진을 연결하지 않음 |

엔진 상태 코드는 진단 폴더의 `에러코드.txt`에 있습니다.

## 개발

```powershell
py -3 -m pip install pyinstaller
py -3 -m unittest discover -s tests -v
cmd /c native\test.cmd
powershell -ExecutionPolicy Bypass -File build.ps1
```

Visual Studio 2022 C++ 빌드 도구가 필요합니다. 결과는 `dist\<버전>`에 생깁니다.

리플레이 전송에는 업로드 토큰이 필요합니다. 빌드할 때 환경변수 `ARENA_UPLOAD_TOKEN`이 있으면 실행 파일에 넣습니다. GitHub Actions에서는 같은 이름의 저장소 Secret을 사용합니다. 토큰이 없는 빌드도 나머지 기능은 모두 작동합니다.

`v0.3.2` 같은 태그를 올리면 GitHub Actions가 테스트와 빌드를 거쳐 릴리스를 만듭니다. 런처의 업데이트 확인은 이 릴리스를 받아 SHA256을 검사합니다.

게임 파일과 사용자 기록은 저장소에 넣지 않습니다. 이전 기록은 [docs/HISTORY.md](docs/HISTORY.md), 32비트 엔진은 [docs/ENGINE_NATIVE.md](docs/ENGINE_NATIVE.md)에 있습니다.
