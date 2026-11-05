# harass-buster

2人がそれぞれ装着した GSR＋PPG（脈波）センサーと、PCで録音した会話を同じ時間軸に並べ、**本人が振り返る価値のある場面**を見つけやすくするハッカソン用IoTプロトタイプ。
パワハラ対策は全企業に義務化されたが、受けた人の最多の行動は「何もしなかった」（厚労省 令和5年度調査）。本人が**気づく → 言葉にする → 自分で選ぶ**ための材料を、会社ではなく本人の手元に渡す。
ハラスメントを判定するシステムではなく、本人の評価を上書きもしない（[設計正本](docs/PROJECT_SPEC.md) §0, §1, §7.4）。
面談中は、本人のボタン・声の大きさ・身体の反応の重なりを、**相手の手元のLEDの本数**で知らせる（双方向。今は画面上の試作。§7.5）。

## 担当範囲

| 部分 | 担当 | 場所 |
| --- | --- | --- |
| Pi Zero Wのセンサー読み取りと送信（ADS1115 / MAX30102）、LEDと入力 | 実機確認はメンバーと分担 | `tools/pi_node.py`, `tools/i2c_sensors.py`, `tools/pi_io.py` |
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
#    → ブラウザで http://localhost:8000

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

端末から届いた値は `http://<PCのIP>:8000/debug.html` で確認できる（サインの内訳も出るので参加者には見せない。`docs/DEVICE_PROTOCOL.md` §8.1）。PCのIPは `ipconfig` で調べる。Windowsファイアウォールで、受信TCP 8000番をプライベートネットワークに限って許可する。どちらかのセンサーが未接続でも、もう片方は動く。**実機とWi-Fi経由の通信はまだ試していない**。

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

## 面談中のLED（画面上の試作）

セッション開始前に「○の身体データをLEDに使う」を本人が選び、セッション中は「手元のLED」パネルのボタンかキー `a` / `b` を押す。Bのサインは「Aの手元」で光る（逆も同じ）。声の大きさはマイク録音中だけ使う。本数の意味と運用ルールは spec §7.5。内訳はセッションの `live_signals.jsonl` に残り、画面やAPIには出ない。

実機のLEDと入力はプロトコルv2で対応した（`docs/DEVICE_PROTOCOL.md` §6）。Piでは `--led-pins` と `--button-pin` で指定する。**実機では未確認**。

## 録音の解析（文字起こし・話者分離・声の大きさ・AI判定）

振り返り画面のボタン、または評価ツールで実行する。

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

### シナリオでの動作確認

```powershell
.venv\Scripts\python -m tools.tts_scenario          # 台本をWindows TTSで音声化 → data/sessions/tts-S1..S5
.venv\Scripts\python -m tools.eval_scenarios        # ①を実行して台本と比較
.venv\Scripts\python -m tools.eval_scenarios --skip-transcribe --classify --repeat 3   # ②を3回実行して、結果のぶれを確認
```

### 安静区間と「普段」

開始後、センサーを着けて2人とも1〜3分黙って過ごし、「安静の記録を終える」を押してから会話を始める。この区間の脈・EDAが各人の「普段」になる（押さなければ会話全体を使う）。

### 相談用の書き出し

振り返り画面で、各発言（と自分の生体反応）の「相談用に含める」にチェックし、「書き出し」を押す。選んだ場面の**前後2分**の会話（時刻・話者・本文・本人の評価とメモ）と、**書き出す本人の**身体の記録を、印刷できるHTMLにする。音声とAIの目安は、チェックしたときだけ含める。相手の生体データは含めない。控えは `data/sessions/<id>/exports/` に残る。どこにも送信しない。

## 保存されるもの（git管理外）

```text
data/sessions/<session_id>/
├── manifest.json     開始/終了時刻、同意フラグ、録音情報、端末ごとの欠損率など
├── sensor_A.jsonl    受信時刻＋生値（1行1サンプル）
├── sensor_B.jsonl
├── live_signals.jsonl  面談中のサインの内訳（画面・APIには出さない）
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
- [docs/TASKS.md](docs/TASKS.md) — 進捗
- [AGENTS.md](AGENTS.md) — CLIエージェント向けの制約
