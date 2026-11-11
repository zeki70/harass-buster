# CLI Agent Instructions — harass-buster

開発の正本は `docs/PROJECT_SPEC.md`、端末との取り決めは `docs/DEVICE_PROTOCOL.md`。進捗は `docs/TASKS.md` に記録する。使い方は `README.md`。

## 担当範囲

- 2026-11-05からArduinoは使わない。端末はPi Zero W＋ADS1115＋MAX30102で、`tools/pi_node.py` がWi-Fiで直接PCへ送る。叩き台はこちらで書いたので、実機の確認と修正はメンバーと分担する。PCでの録音・文字起こし・画面（`web/`）はこちらの担当。
- プロトコルを変える場合は `v` を上げ、`DEVICE_PROTOCOL.md` の変更履歴とメンバーへの連絡を必ず行う。

## 不変条件

- 当面は模擬1on1と合成データ。実際の職場の録音・データ収集は行わない。例外（2026-11-11 決定）: 動画デモで、公開されている実際のパワハラの動画をPCで流し、その再生音を録る。動画は保存しない。録れた音声・結果はPC内だけに置き、gitや外部に出さない。Geminiに送るのは明示的に選んだときだけ。
- 生体反応だけで不快感・ハラスメント・加害者を断定しない。「パワハラ確率」のような数値を作らない。
- 「あなたはハラスメントを受けた」と伝えない。本人の評価（不快ではない等）を上書きしたり、再考を迫ったりしない。
- 相手の身体のデータ（波形・反応・「普段」・同時反応の有無）と、相手の評価・ふりかえりは、画面にもAPIにも出さない。本人のデータは本人のトークンを付けた `/api/me/<A|B>/...` と `/ws/me/<A|B>` だけが返す（`server/person_view.py`）。運営画面のAPIには身体のデータを載せない。例外はデモモードの `/api/sessions/<id>/overview`（まとめて解析の後だけ、2人分の結果。本人の評価・ふりかえり・送ったものは含めない）。
- 面談中は計測だけをし、相手には何も見せない（2026-11-11 LED案は撤回。spec §1, §7.5）。ハード担当向けの `web/debug.html` は生の値が出るので、参加者に見せない。
- 相談窓口へのレポートは、本人がプレビューを確認して自分で送ったときだけ出す。生体反応やAIの段階を理由に送信を勧めない。相手の生体データは含めない（spec §7.6）。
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
| `server/person_view.py`, `server/person_auth.py`, `server/person_api.py` | 本人ごとの表示の絞り込み、トークン、本人画面のAPI |
| `server/consult.py` | 面談後のふりかえり（`feedback.json`）と、本人が送る相談窓口へのレポート（spec §7.6） |
| `server/analysis/gsr_quality.py` | GSRの張り付き（指が離れた値）と跳び（付け直し）の除外 |
| `server/main.py` | FastAPIアプリ、REST API、WebSocket |
| `server/debug_feed.py` | 端末デバッグ画面への通知。届いた内容をそのまま送る |
| `tools/pi_node.py`, `tools/i2c_sensors.py` | Pi上のセンサー読み取り、PCへの送信 |
| `tools/` | シミュレーター、送信の共通部分。`bridge.py` はArduino用で、現在は使わない |
| `web/` | 素のHTML/JS（ビルド不要）。`index.html` は運営画面、`me.html` は本人画面、`debug.html` はハード担当向けの端末デバッグ画面（`--debug` のときだけ）、`desk.html` は模擬の相談窓口の受信箱 |

## 作業の進め方

1. 変更前に `python -m pytest -q` が通ることを確認する。変更後も同様に確認する。
2. 実機で確かめていないことを「動作確認済み」と書かない。
3. 重要な設計変更は理由を短く `docs/TASKS.md` に残す。
