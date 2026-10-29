# CLI Agent Instructions — harass-buster (Re:Speak)

開発の正本は `docs/PROJECT_SPEC.md`、端末との取り決めは `docs/DEVICE_PROTOCOL.md`。進捗は `docs/TASKS.md` に記録する。使い方は `README.md`。

## 担当範囲

- Arduinoのファームウェアはメンバーの担当。こちらは `DEVICE_PROTOCOL.md` を守る受信側（`tools/bridge.py`, `server/`）と、PCでの録音・文字起こし・画面（`web/`）を担当する。
- プロトコルを変える場合は `v` を上げ、`DEVICE_PROTOCOL.md` の変更履歴とメンバーへの連絡を必ず行う。

## 不変条件

- 当面は模擬1on1と合成データ。実際の職場の録音・データ収集は行わない。
- 生体反応だけで不快感・ハラスメント・加害者を断定しない。「パワハラ確率」のような数値を作らない。
- 未確認の電源・電圧・人体接触回路の安全性を推測しない。
- 録音・生体情報・本人評価・キー類をgitに含めない（`data/` は `.gitignore` 済み）。
- 音声・文字起こしはローカル処理が既定。外部APIへの送信は、明示的にオプトインした場合だけにする。
- 会議中のライブ波形は、参加者以外に見せない運用を前提にする。

## 構成

| パス | 役割 |
| --- | --- |
| `server/schemas.py` | プロトコルv1の検証（pydantic） |
| `server/stats.py` | 端末ごとの欠損・再起動・時計オフセット・接触判定（イミュータブル） |
| `server/session.py` | セッションの開始/停止、保存、統計 |
| `server/storage.py` | `data/sessions/<id>/` の読み書き |
| `server/timeline.py` | 端末時刻をセッション時刻へ変換 |
| `server/audio_capture.py` | PCマイク → WAV |
| `server/transcription.py` | faster-whisper（ローカル）、話者の手動設定 |
| `server/main.py` | FastAPIアプリ、REST API、WebSocket |
| `tools/` | ブリッジ、シミュレーター、送信の共通部分 |
| `web/` | 素のHTML/JS（ビルド不要） |

## 作業の進め方

1. 変更前に `python -m pytest -q` が通ることを確認する。変更後も同様に確認する。
2. 実機で確かめていないことを「動作確認済み」と書かない。
3. 重要な設計変更は理由を短く `docs/TASKS.md` に残す。
