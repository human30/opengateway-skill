[English](README.md) | **한국어**

# OpenGateway 스킬

[OpenGateway](https://opengateway.ai/) 키 하나로 다른 모델에게 묻기, 음성 만들기와 받아쓰기, 이미지, 영상, 디시전, 임베딩, 잔액 조회까지 하는 에이전트 스킬이에요. Antigravity에 맞춰 만들었고, `SKILL.md`를 읽는 다른 에이전트에서도 돼요.

> OpenGateway 소개: https://opengateway.ai/?ref=EY8ZB6QM — 이 링크는 추천(레퍼럴) 링크예요. 내 쉐어는 0%이고, 레퍼러가 100% 가져가는 코드예요.

- `SKILL.md`와 Python 스크립트뿐이에요. 켜 두는 서버도, 더 설치하는 패키지도 없어요.
- Python 3.9 이상이 필요해요.
- OpenGateway의 공식 제품이 아니에요.

## Antigravity에 설치하기

아래 명령은 Mac의 터미널과 Windows의 PowerShell에서 같아요. Windows에서는 `python3`를 `python`으로 바꿔요.

1. 스킬 폴더에 내려받아요.

   ```bash
   git clone https://github.com/human30/opengateway-skill "$HOME/.gemini/config/skills/opengateway"
   ```

2. API 키를 한 번 넣어요. 치는 동안 화면에 보이지 않고, 맞는 키인지 확인한 다음 내 컴퓨터의 `~/.config/opengateway/key`에 저장해요.

   ```bash
   python3 "$HOME/.gemini/config/skills/opengateway/scripts/opengateway.py" login
   ```

3. 새 대화에서 "OpenGateway 잔액 알려줘"라고 해보세요. 무료 조회예요. 샌드박스 밖에서 실행해도 되는지 물으면 허용해 주세요.

업데이트는 `git -C "$HOME/.gemini/config/skills/opengateway" pull`이에요. 키를 바꿀 때는 2번을 다시 하고, 지울 때는 `~/.config/opengateway` 폴더를 지우면 돼요.

**opengateway-mcp를 이미 설치했다면** 둘이 섞이지 않게 먼저 꺼요. `agy plugin uninstall opengateway`를 실행하거나, Antigravity의 **Plugins > Installed**에서 OpenGateway 옆 **⋮**를 눌러 끄면 돼요.

## 할 수 있는 일

모든 비용은 내 OpenGateway 잔액에서 나가요. 가격은 2026-12-26(`chat`은 2026-12-29)에 OpenGateway의 모델 페이지에서 본 값이라 바뀔 수 있어요.

| 하고 싶은 일 | 명령 | 비용 |
| --- | --- | --- |
| 모델 하나나 여러 개에 묻기 (파일, 이미지, 웹 검색도) | `chat` | 토큰당. 기본 모델 `deepseek/deepseek-v4.1-flash-eco`는 100만 토큰에 입력 $0.03, 출력 $0.12 (90% 할인 중이고 정가는 $0.30, $1.20). 웹 검색은 한 번에 기본 모델 $0.007, GPT-6 Luna $0.010이 더 들어요 |
| 글을 음성으로 | `speak` | 100만 자에 $10 |
| 녹음을 글로 | `transcribe` | 1분에 $0.002 |
| 이미지 만들기, 고치기 | `image` | 기본 모델은 장당 $0.010 |
| 영상 만들기 (4~15초) | `video`, `video-status` | 1초에 480p $0.038, 768p $0.08, 2K $0.13 |
| 디시전 (예/아니요 확률, 고르기, 점수) | `decide` | 토큰당, 아주 쌈 |
| 임베딩, 질문에 맞는 글 순위 | `embed` | 토큰당 |
| 잔액, 모델과 가격, 답변 하나의 실제 비용 | `balance`, `models`, `cost` | 무료 |

에이전트에게 말로 시키면 되고, 터미널에서 직접 써도 돼요. 옵션은 `opengateway.py 명령 --help`에 있어요.

**모델이 막히면 다른 모델이 대신 답해요.** `chat`으로 물은 모델이 멈췄거나 붐비거나 내 키로 못 쓰는 모델이면, 바로 다음 모델이 답해요. 순서는 `openai/gpt-6-luna`, 그다음 `anthropic/claude-haiku-5-5`예요. 둘 다 100만 토큰에 입력 $0.10, 출력 $0.50라서 기본 모델의 지금 가격보다 3~4배 비싸요. 어느 모델이 답했고 얼마인지는 결과에 나와요.

- 다른 모델로 바꾸려면 `--fallback 모델ID`를 붙여요. 여러 번 붙이면 그 순서대로 넘어가요.
- 끄려면 `--fallback none`을 붙여요. 에이전트에게 말로 해도 돼요.
- 콘텐츠 정책처럼 요청 자체가 거절된 경우에는 넘어가지 않아요.
- 웹 검색은 GPT-6 Luna로만 넘어가요. Claude Haiku 페이지에는 검색 가격이 없거든요.
- `chat`만 이렇게 해요. 다른 명령은 늘 한 모델만 써요.

**여러 모델에 한꺼번에 물을 수 있어요.** "GPT-6 Luna랑 Claude Haiku에 같이 물어보고 비교해줘"라고 하거나 `--compare 모델ID`를 두 번에서 다섯 번 붙여요. 모델들이 동시에 답하고, 답이 차례로 나와요. 모델마다 돈이 들고, 합계가 결과에 나와요. 비용을 알 수 없는 모델이 있으면 합계 이름에 `partial_`이 붙고, 그 모델은 `unpriced_models`에 나와요. `--web`을 쓰면 가격을 아는 검색 비용은 합계에 넣고, 검색 비용이 빠진 모델은 `unpriced_searches`에 나와요. `--dry-run`에서는 모델이 몇 번 검색할지 미리 알 수 없어서 모든 모델이 여기에 나와요. 하나가 실패해도 나머지 답은 받아요. 이때는 막힌 모델 대신 다른 모델이 답하지 않아요.

**대화를 이어 갈 수 있어요.** "그 모델한테 이어서 물어봐"라고 하거나, 답에 나온 `conversation` 값을 `--continue`로 넘겨요. 모델은 스스로 기억하지 못해서 앞의 질문과 답을 새 질문과 함께 다시 보내요. 그래서 길어질수록 입력이 늘지만, 모델의 캐시에 남아 있는 앞부분은 더 싸요. OpenGateway 문서에는 캐시가 5분 간다고 돼 있고, 2026-12-25에 재 보니 Eco는 58분 뒤에도 남아 있었어요. 캐시에서 읽은 토큰 수는 결과에 나와요. 모델이나 생각 수준, 웹 검색 여부를 바꾸면 캐시는 처음부터 다시 쌓여요.

**라이브(실시간 음성 대화)는 안 돼요.** OpenGateway에 실시간 모델이 없어요.

이미지와 웹 검색은 Antigravity에도 있어서, "OpenGateway로"라고 말할 때만 이 스킬을 쓰게 해 뒀어요.

## 돈과 파일을 지키는 방법

- **두 번 결제하지 않아요.** 돈이 드는 요청은 자동으로 다시 보내지 않아요. OpenGateway가 "시작하기 전에 거절했다"고 답한 경우만 다시 보내거나 다음 모델에게 보내요.
- **같은 요청은 한 시간 동안 기억해요.** 다시 부르면 새로 결제하지 않고 아까 결과를 줘요. 답을 못 받고 끊긴 요청은 결제됐을 수 있다고 알리고 멈춰요. 정말 새로 만들 때만 `--again`을 붙여요. 영상은 하루 동안 기억해요.
- **가격을 먼저 볼 수 있어요.** `--dry-run`을 붙이면 보내지 않고 가격만 보여줘요. `chat`은 대신 답할 수 있는 모델들의 가격도 같이 보여주고, 여러 모델에 물을 때는 합계도 보여줘요. 캐시에서 얼마나 읽을지는 보내기 전에는 알 수 없어서, 대화를 이어 갈 때는 캐시가 없다고 보고 계산해요. 영상은 에이전트가 먼저 가격을 말하고 물어보게 해 뒀어요.
- **영상은 주문과 받기를 나눴어요.** 작업 번호가 남아서 나중에 받아도 돼요.
- **비밀 파일은 안 보내요.** 이미지와 오디오는 내용을 보고 확인하고, `.env`나 키 파일은 거절해요.
- **있던 파일은 덮어쓰지 않아요.** 시스템 폴더와 `.ssh` 같은 폴더에도 저장하지 않아요.
- **키는 OpenGateway에만 보내요.** 나만 읽을 수 있는 파일에 있고, Antigravity의 터미널 샌드박스는 이 폴더를 못 봐요. 다만 샌드박스 밖에서 실행을 허용한 명령은 읽을 수 있으니, 키에 사용 한도를 걸어 두면 더 안전해요.

채팅 답, 받아쓴 글, 디시전 결과 같은 최근 요청의 답도 `~/.config/opengateway/requests`에 하루 동안 남아요. 영상 주문은 30일 동안 남아요. 오래된 기록은 다음에 돈이 드는 명령을 쓸 때 지워요. `~/.config/opengateway/locks`의 빈 파일은 두 명령이 같은 요청을 동시에 결제하지 않게 막는 용도예요.

대화를 이어 갈 수 있게 질문, 이미지, 답도 `~/.config/opengateway/conversations`에 나만 읽을 수 있게 저장하고, 마지막 답에서 24시간이 지나면 지워요. 지우는 건 그 뒤에 `chat`을 쓸 때예요. 환경 변수 `OPENGATEWAY_KEEP_CHATS=off`를 두면 `chat`의 질문, 이미지, 답을 이 폴더에도 `requests`에도 저장하지 않아요. 두 번 결제하지 않도록 요청의 지문(해시)과 시각만 남겨요. 그래서 한 시간 안에 같은 요청을 다시 하면 보여줄 답이 없으니, 이미 결제됐다고 알리고 멈춰요. `--again`을 붙이면 돈을 내고 다시 물어요. 전에 저장된 것은 지우지 않고, 다른 명령이나 `--out`으로 저장한 파일에는 적용되지 않아요.

## 매번 묻지 않게 하기

Antigravity는 기본 설정에서 샌드박스 밖 명령마다 물어봐요. 돈이 드는 명령은 그대로 두고, 무료 조회만 허용 목록에 넣는 걸 추천해요. `/Users/나`는 내 홈 폴더로 바꿔요.

```text
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py balance)
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py models)
command(python3 /Users/나/.gemini/config/skills/opengateway/scripts/opengateway.py video-status)
```

## 다른 에이전트에서 쓰기

그 에이전트의 스킬 폴더에 `opengateway`라는 이름으로 내려받으면 돼요. 키는 같이 써요. 키 파일 대신 환경 변수 `OPENGATEWAY_API_KEY`를 줘도 돼요.

## 코드

`opengateway.py`에 명령이, `og_http.py`에 통신이, `og_local.py`에 키와 파일과 요청 기록이 있어요.

```bash
python3 -m unittest discover -s tests
```

테스트는 가짜 서버만 써서 돈이 들지 않아요.

MIT License.
