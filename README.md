# harass-buster（Re:Speak）

2人がそれぞれ装着した GSR＋PPG（脈波）センサーと、PCで録音した会話を同じ時間軸に並べ、**本人が振り返りたい場面**を見つけやすくするハッカソン用IoTプロトタイプ。
ハラスメントを判定するシステムではない（[設計正本](docs/PROJECT_SPEC.md) §0, §7.4）。

## 担当範囲

| 部分 | 担当 | 場所 |
| --- | --- | --- |
| Arduino（GSR / MAX30102 読み取り、シリアル出力） | メンバー | 別途（このリポジトリに追加してもよい: `firmware/`） |
| Arduino ⇔ PC の通信仕様 | 共通 | [docs/DEVICE_PROTOCOL.md](docs/DEVICE_PROTOCOL.md) |
| シリアル→WebSocket ブリッジ（PC直挿し / Pi Zero） | このリポジトリ | `tools/bridge.py` |
| PCサーバー（受信・保存・録音・文字起こし・画面） | このリポジトリ | `server/`, `web/` |
| 合成データの端末シミュレーター | このリポジトリ | `tools/simulator.py` |

```text
Arduino A ─USB→ bridge ─WebSocket─┐
Arduino B ─USB→ bridge ─WebSocket─┼─> PCサーバー :8000 ── data/sessions/<id>/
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

# 2b) 実機あり: ArduinoをPCに挿して、端末ごとにブリッジを起動
.venv\Scripts\python -m tools.bridge --port COM3 --device A
.venv\Scripts\python -m tools.bridge --port COM4 --device B
```

### Wi-Fi構成（Pi Zero W / 2 W上でブリッジを動かす）

```bash
# Pi側（PCと同じWi-Fiにつなぐ。tools/ を丸ごとコピー）
pip install -r requirements-bridge.txt
python3 -m tools.bridge --port /dev/ttyACM0 --device A --server ws://<PCのIP>:8000
```

PCのIPは `ipconfig` で調べる。Windowsファイアウォールで、受信TCP 8000番をプライベートネットワークに限って許可する。**Wi-Fi経由の通信はまだ実機で試していない**。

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
| 環境変数 `RESPEAK_WHISPER_MODEL` | `small` | `tiny` / `base` / `small` / `medium`。初回実行時に自動でダウンロードされる |
| 環境変数 `RESPEAK_DEVICE_TOKEN` | なし | 設定すると、端末は `?token=` を付けないと接続できない（ブリッジ・シミュレーターは `--token`） |

LAN上の端末から接続できるよう、サーバーは `0.0.0.0` で待ち受ける。**外部へは公開しないこと**。Windowsファイアウォールで8000番を許可する必要があるかもしれない。

## 保存されるもの（git管理外）

```text
data/sessions/<session_id>/
├── manifest.json     開始/終了時刻、同意フラグ、録音情報、端末ごとの欠損率など
├── sensor_A.jsonl    受信時刻＋生値（1行1サンプル）
├── sensor_B.jsonl
├── audio.wav         16 kHz mono
└── transcript.json   セッション開始からのms、本文、話者（手入力）
```

## テスト

```powershell
.venv\Scripts\python -m pytest -q
```

## 文書

- [docs/PROJECT_SPEC.md](docs/PROJECT_SPEC.md) — 企画・設計の正本
- [docs/DEVICE_PROTOCOL.md](docs/DEVICE_PROTOCOL.md) — Arduino担当に渡す通信仕様
- [docs/TASKS.md](docs/TASKS.md) — 進捗
- [AGENTS.md](AGENTS.md) — CLIエージェント向けの制約
