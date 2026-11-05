# CLI Agent Instructions — harass-buster

開発の正本は `docs/PROJECT_SPEC.md`、端末との取り決めは `docs/DEVICE_PROTOCOL.md`。進捗は `docs/TASKS.md` に記録する。使い方は `README.md`。

## 担当範囲

- 2026-11-05からArduinoは使わない。端末はPi Zero W＋ADS1115＋MAX30102で、`tools/pi_node.py` がWi-Fiで直接PCへ送る。叩き台はこちらで書いたので、実機の確認と修正はメンバーと分担する。PCでの録音・文字起こし・画面（`web/`）はこちらの担当。
- プロトコルを変える場合は `v` を上げ、`DEVICE_PROTOCOL.md` の変更履歴とメンバーへの連絡を必ず行う。

## 不変条件

- 当面は模擬1on1と合成データ。実際の職場の録音・データ収集は行わない。
- 生体反応だけで不快感・ハラスメント・加害者を断定しない。「パワハラ確率」のような数値を作らない。
- 「あなたはハラスメントを受けた」と伝えない。本人の評価（不快ではない等）を上書きしたり、再考を迫ったりしない。
- 面談中のLEDは相手に本数だけを見せる。本数は「サインの重なり」で、嫌さの度合いとして表示しない。何で光ったかの内訳を画面やAPIに出さない（spec §7.5）。例外はハード担当向けの `web/debug.html` だけで、模擬データの開発用。参加者に見せない。
- 身体データをLEDに使うのは、本人がセッションごとにオプトインしたときだけ。本人はいつでも切れる。
- 未確認の電源・電圧・人体接触回路の安全性を推測しない。
- 録音・生体情報・本人評価・キー類をgitに含めない（`data/` は `.gitignore` 済み）。
- 音声・文字起こしはローカル処理が既定。外部APIへの送信は、明示的にオプトインした場合だけにする。
- 会議中のライブ波形は、参加者以外に見せない運用を前提にする。相手にも生の波形は見せない。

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
| `server/live/` | 面談中のLED: 点灯ルール、簡易検出、内訳の記録（spec §7.5） |
| `server/main.py` | FastAPIアプリ、REST API、WebSocket |
| `server/debug_feed.py` | 端末デバッグ画面への通知。届いた内容をそのまま送る |
| `tools/pi_node.py`, `tools/i2c_sensors.py`, `tools/pi_io.py` | Pi上のセンサー読み取り、PCへの送信、LEDと本人のサインの入力 |
| `tools/` | シミュレーター、送信の共通部分。`bridge.py` はArduino用で、現在は使わない |
| `web/` | 素のHTML/JS（ビルド不要）。`debug.html` はハード担当向けの端末デバッグ画面 |

## 作業の進め方

1. 変更前に `python -m pytest -q` が通ることを確認する。変更後も同様に確認する。
2. 実機で確かめていないことを「動作確認済み」と書かない。
3. 重要な設計変更は理由を短く `docs/TASKS.md` に残す。
