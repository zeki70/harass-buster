# harass-buster

2人がそれぞれ装着した GSR＋PPG（脈波）センサーと、PCで録音した会話を同じ時間軸に並べ、**本人が振り返る価値のある場面**を見つけやすくするハッカソン用IoTプロトタイプ。
パワハラ対策は全企業に義務化されたが、受けた人の最多の行動は「何もしなかった」（厚労省 令和5年度調査）。本人が**気づく → 言葉にする → 自分で選ぶ**ための材料を、会社ではなく本人の手元に渡す。
ハラスメントを判定するシステムではなく、本人の評価を上書きもしない（[設計正本](docs/PROJECT_SPEC.md) §0, §1, §7.4）。
面談中は計測だけを行い、相手には何も見せない。面談の後で本人がふりかえりを残し、**必要なら自分で相談窓口にレポートを送れる**（§7.6。2026-11-11、面談中のLED案は撤回）。

## 担当範囲

| 部分 | 担当 | 場所 |
| --- | --- | --- |
| Pi Zero Wのセンサー読み取りと送信（ADS1115 / MAX30102） | 実機確認はメンバーと分担 | `tools/pi_node.py`, `tools/i2c_sensors.py` |
| 端末 ⇔ PC の通信仕様 | 共通 | [docs/DEVICE_PROTOCOL.md](docs/DEVICE_PROTOCOL.md) |
| PCサーバー（受信・保存・録音・文字起こし・画面） | このリポジトリ | `server/`, `web/` |
| 合成データの端末シミュレーター | このリポジトリ | `tools/simulator.py` |

```text
Pi Zero W A ─Wi-Fi WebSocket─┐
Pi Zero W B ─Wi-Fi WebSocket─┼─> PCサーバー :8000 ── data/sessions/<id>/
PCマイク ──────────────────────────┘         └─ ブラウザ http://localhost:8000
```

## セットアップ（Windows / Python 3.11+）

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
```

## 動かす

```powershell
# 1) サーバー（PCマイクで録音。マイクを使わないなら --no-audio）
.venv\Scripts\python -m server.main
#    → 運営画面 http://localhost:8000 、本人画面 http://localhost:8000/me.html?person=A（Bも同様）
#    端末デバッグ画面を使うときだけ --debug を付ける

# 2a) 実機なし: 合成データのA/B端末
.venv\Scripts\python -m tools.simulator
#     欠損や再起動も試せる: --drop 0.02 --reboot-after 60

```

### 実機（Pi Zero W）

PCと2台のPiを、同じスマホのテザリングにつなぐ（Pi Zero Wは2.4 GHzのみ）。配線は spec §3。

```bash
# Pi側。tools/ の __init__.py, i2c_sensors.py, pi_io.py, pi_node.py, ws_sender.py をコピーしておく
~/gsr-env/bin/pip install "websockets>=12"
~/gsr-env/bin/python -m tools.pi_node --device A --server ws://<PCのIP>:8000
```

端末から届いた値は、サーバーを `--debug` 付きで起動したときだけ `http://<PCのIP>:8000/debug.html` で確認できる（2人分の生の値が出るので、参加者のいる面談中は使わない。`docs/DEVICE_PROTOCOL.md` §8.1）。PCのIPは `ipconfig` で調べる。Windowsファイアウォールで、受信TCP 8000番をプライベートネットワークに限って許可する。どちらかのセンサーが未接続でも、もう片方は動く。**実機とWi-Fi経由の通信はまだ試していない**。

画面の使い方:

1. 端末A/Bが「受信中」になり、サンプルレートと欠損率が出ていることを確認する
2. 同意チェックを入れて「開始」を押すと、録音と保存が始まる。面談中はライブ波形を「隠す」
3. 「停止」すると振り返り画面が開く。「文字起こし実行」を押す（すべてこのPC内で処理し、外部には送らない）
4. 各発言に話者A/Bを付ける。発言や波形をクリックすると、その位置から再生する

### 主なオプション

| 設定 | 既定値 | 説明 |
| --- | --- | --- |
| `--port` | 8000 | サーバーのポート |
| `--mic` | OSの既定 | 録音デバイスの番号または名前（`python -m sounddevice` で一覧表示） |
| `--data-dir` | `data/sessions` | 保存先 |
| 環境変数 `HARASS_BUSTER_WHISPER_MODEL` | `small` | `tiny` / `base` / `small` / `medium`。初回実行時に自動でダウンロードされる |
| 環境変数 `HARASS_BUSTER_DEVICE_TOKEN` | なし | 設定すると、端末は `?token=` を付けないと接続できない（`pi_node.py`・シミュレーターは `--token`） |

LAN上の端末から接続できるよう、サーバーは `0.0.0.0` で待ち受ける。**外部へは公開しないこと**。Windowsファイアウォールで8000番を許可する必要があるかもしれない。

## 画面と見えるもの

| 画面 | URL | 見えるもの |
| --- | --- | --- |
| 運営 | `/` | セッションの開始・停止、端末の接続状態、解析の実行、話者の修正。**デモモードでは、まとめて解析の後に2人分の波形・反応・AIの目安も出る**（本人の評価・ふりかえり・送ったものは出ない）。デモでないときは身体のデータ・AIの結果は出ない |
| 本人（A / B） | `/me.html?person=A` | 自分の端末の状態と波形、自分の反応、相手の発言と自分の発言へのAIの目安、自分の評価・ふりかえり・相談窓口への送信。**相手の身体のデータと評価は出ない** |
| 相談窓口（模擬） | `/desk.html` | 本人が送ったレポート |
| 端末デバッグ | `/debug.html` | `--debug` で起動したときだけ。2人分の生の値 |

**デモのとき**は `python -m server.main --demo`（または `.env` に `HARASS_BUSTER_DEMO=1`）で起動する。本人画面はトークンなしで開け、開始時の同意チェックは入った状態になり、相談窓口もトークンなしで開ける。画面ごとに本人の分しか表示しない点は同じ。**模擬データ・模擬面談専用**。

**デモの流れ（毎回、録音直後から）**: 運営画面の「元にする録音」を選び（合成の生体データ付きの `tts-S*-phys` が既定）、「録音直後のセッションを作る」を押す。録音と生体データだけを複製した新しいセッション（`demo-日時`）ができるので、「まとめて解析」を押す。A・Bの画面は自動で更新され、解析が終わると結果が出る。元のセッションは変わらない。

**結果は「まとめて解析」が終わるまで出ない**: それまでは、運営画面にも本人画面にも、文字起こし・AIの目安・反応は表示されない（①だけを実行しても出ない）。この決まりより前に文字起こし済みのセッションは、`.venv\Scripts\python -m tools.release_existing --apply` で一括して表示できる（生体の統合を今のコードでやり直す。Geminiには送らない）。

デモでないとき、本人画面にはトークンが要る。`.env` に `HARASS_BUSTER_TOKEN_A` / `HARASS_BUSTER_TOKEN_B` を書いておくと固定される。書いていなければ、サーバーを起動するたびにターミナルへ新しいトークンが表示されるので、それぞれ本人にだけ渡す。サーバー側でも本人の分だけを返す（`server/person_view.py`）。会話の文字起こしと録音は2人とも見られる。

## 動画デモ（PCの再生音を録る）

1人がセンサーを着けて動画を見て、そのときの身体の反応と動画の音声を合わせて振り返るデモ。

1. 運営画面の「音声の入力」で **PCの再生音** を選び、「センサーを着けて動画を見る人（される側）」を選ぶ（端末Aを着けるならA）。
2. 「開始」→ 安静の記録 → PCで動画を再生 → 終わったら「停止」。録音されるのは、PCの既定の出力（イヤホンやスピーカー）から流れている音。マイクは使わない。
3. 「まとめて解析」。動画の中で強い言い方をしている人の発言の話者を、もう一方のID（Aが見たならB）にそろえ、必要なら②をやり直す。
4. 見る人の画面（例: `me.html?person=A`）に自分の反応と相手の発言へのAIの目安、もう一方の画面（`?person=B`）に「する側」としての自分の発言へのAIの目安が出る。

- Windowsのみ（`PyAudioWPatch`、WASAPIのループバック）。何も再生していない間は無音で埋めて、センサーと時刻がずれないようにしている。
- 動画は保存しない。録れた音声と結果はこのPCの中だけに置く（`data/` はgit管理外）。**Geminiを使うと、動画の中の実在の人の発言をGoogleに送る**ので、使うかどうかは慎重に決める。

## 面談のあとで: ふりかえりと相談窓口

本人画面の「面談のあとで」で、「今日の面談はどうでしたか」とメモを保存する。答えはそのまま保存され、システムが聞き直すことはない。

必要なときだけ「相談窓口にレポートを送る」を開く。メッセージを書き、送りたい場面に「相談用に含める」を付けて「送る内容を確認」→ プレビューを見て同意にチェック →「相談窓口に送る」。場面を選ばず、ふりかえりとメッセージだけでも送れる。相手の生体データは含まれない。送ったものはアプリから取り消せない（spec §7.6）。

| 設定 | 内容 |
| --- | --- |
| 環境変数 `HARASS_BUSTER_DESK_TOKEN` | 相談窓口のトークン。**未設定だと送信できない** |
| 届け先 | このPCの `data/desk_inbox/`（模擬の受信箱） |
| 窓口役の画面 | `http://localhost:8000/desk.html` でトークンを入れて読む |

## 録音の解析（文字起こし・話者分離・声の大きさ・AI判定）

振り返り画面の「まとめて解析」で①と生体との統合を行い、Geminiを使うときは同じ1回の送信で**文ごとの話者（内容と口調から）と段階**を決めてから統合し直す（声からの話者分離は推定として渡すだけ。②だけを実行し直したときは話者を変えないので、手で直した話者は残る）。「AI判定にGeminiを使う」にチェックしたときだけ②まで続ける（チェックはセッションごとで、持ち越さない）。個別のボタンと評価ツールも使える。

| 段階 | 処理 | 場所 |
| --- | --- | --- |
| ① | faster-whisper で単語ごとの時刻付き文字起こし → sherpa-onnx で話者分離（2人）→ 単語を話者に割り当てて発言にまとめる → 発言ごとの声の大きさ（同じ話者の中央値との差、dB） | すべてローカル |
| ② | 発言テキスト・話者・声の大きさ・重なりを [docs/rubric_v1.md](docs/rubric_v1.md)（厚労省の6類型ベース）と一緒に Gemini へ送り、段階0〜3を付ける。**段階2以上を振り返り候補**とする | **Googleに送信**（架空・同意済みデータのみ） |

### 話者分離モデル（初回のみ）

```bash
mkdir -p models && cd models
curl -L -o seg.tar.bz2 https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-segmentation-models/sherpa-onnx-pyannote-segmentation-3-0.tar.bz2
tar xjf seg.tar.bz2 && rm seg.tar.bz2
curl -L -o 3dspeaker_eres2net_base_16k.onnx https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/3dspeaker_speech_eres2net_base_sv_zh-cn_3dspeaker_16k.onnx
```

モデルがない場合、話者分離は行わず、話者は手動で設定する。

### Gemini

`.env.example` を `.env` にコピーし、`GEMINI_API_KEY` を設定する（https://aistudio.google.com/ で発行）。無料枠では、入力がGoogleのサービス改善に使われることがあるため、実際の会話は送らない。最新の利用規約を確認すること。

使うモデルは `GEMINI_MODEL`（既定 `gemini-3.8-flash`）。混雑（503）や回数制限（429）のときは短い間隔で約90秒やり直し、それでも駄目なら予備のモデル `GEMINI_FALLBACK_MODELS`（既定 `gemini-3.6-flash,gemini-3.5-flash`、空にすると予備なし）に順に切り替える。応答のないリクエストは120秒（`GEMINI_TIMEOUT_S`）で打ち切り、同じように扱う。結果には実際に答えたモデル名が残る。モデルが違うと段階の付け方が変わることがあるので、比べるときは結果のモデル名を確認する。

### シナリオでの動作確認

```powershell
.venv\Scripts\python -m tools.tts_scenario          # 台本をWindows TTSで音声化 → data/sessions/tts-S1..S5
.venv\Scripts\python -m tools.eval_scenarios        # ①を実行して台本と比較
.venv\Scripts\python -m tools.eval_scenarios --skip-transcribe --classify --repeat 3   # ②を3回実行して、結果のぶれを確認
```

### 安静区間と「普段」

開始後、センサーを着けて2人とも1〜3分黙って過ごし、「安静の記録を終える」を押してから会話を始める。この区間の脈・EDAが各人の「普段」になる（押さなければ会話全体を使う）。5分を過ぎると押せない（11/5の記録で、終わり近くに押されて会話全体が「安静」になっていたため）。

センサーは最後まで着けたままにする。GSRの張り付き（指が離れたときの値）と跳び（付け直し）は解析から除くが、その間の反応は分からない。

### 相談用の書き出し

振り返り画面で、各発言（と自分の生体反応）の「相談用に含める」にチェックし、「書き出し」を押す。選んだ場面の**前後2分**の会話（時刻・話者・本文・本人の評価とメモ）と、**書き出す本人の**身体の記録を、印刷できるHTMLにする。音声とAIの目安は、チェックしたときだけ含める。相手の生体データは含めない。控えは `data/sessions/<id>/exports/` に残る。どこにも送信しない。

## 保存されるもの（git管理外）

```text
data/sessions/<session_id>/
├── manifest.json     開始/終了時刻、同意フラグ、録音情報、端末ごとの欠損率など
├── sensor_A.jsonl    受信時刻＋生値（1行1サンプル）
├── sensor_B.jsonl
├── feedback.json     面談後のふりかえり（本人の答えとメモ）
├── consult_sent.json 相談窓口に送った記録（受付番号・日時・範囲）
├── audio.wav         16 kHz mono
├── transcript.json   発言（セッション開始からのms）、話者、声の大きさ、重なり
└── analysis.json     AI判定（段階・類型・根拠）と振り返り候補
```

## テスト

```powershell
.venv\Scripts\python -m pytest -q
```

## 文書

- [docs/PROJECT_SPEC.md](docs/PROJECT_SPEC.md) — 企画・設計の正本
- [docs/DEVICE_PROTOCOL.md](docs/DEVICE_PROTOCOL.md) — 端末とPCの通信仕様
- [docs/HOME_SETUP.md](docs/HOME_SETUP.md) — メンバーが自宅で動かす手順
- [docs/TASKS.md](docs/TASKS.md) — 進捗
- [AGENTS.md](AGENTS.md) — CLIエージェント向けの制約
