# Re:Speak デバイス通信仕様 v1（Arduino担当 ⇔ PCサーバー）

> 2026-10-29 作成。PCサーバー（`server/`）はこの仕様で実装済み。変更する場合は `v` を上げ、この文書に変更履歴を書く。

## 0. 全体像

```text
Arduino ──USBシリアル(JSON Lines)──> ブリッジ ──WebSocket(JSON)──> PCサーバー :8000
                                      │
                                      ├─ Pi Zero 上の bridge（本番想定）
                                      └─ PC 上の tools/bridge.py（開発用。ArduinoをPCに直挿し）
```

**Arduino担当が守るのは §1 だけ**。§2 はブリッジ（Pi / ESP32 等）を作る人向け。`tools/bridge.py` がその参照実装で、Pi上でもそのまま動く（Python 3.9+、`pip install -r requirements-bridge.txt` のみ。pydantic不要）。

## 1. Arduino → ブリッジ（USBシリアル）

| 項目 | 値 |
| --- | --- |
| ボーレート | **115200**（9600では50 Hzのデータを流しきれない） |
| 形式 | 1行 = 1 JSONオブジェクト、行末 `\n`（`\r\n` も可）、UTF-8/ASCII |
| 1行の最大長 | 256 バイト |
| A/Bの区別 | 同じファームウェアで `device_id` の定数だけ `"A"` / `"B"` に変える |

### 共通フィールド（全行に必須）

| キー | 型 | 意味 |
| --- | --- | --- |
| `v` | int | 仕様バージョン。常に `1` |
| `type` | string | `"hello"` / `"gsr"` / `"ppg"` / `"status"` |
| `device_id` | string | `"A"` または `"B"` |
| `seq` | uint32 | **全種類共通**の連番。1行出すごとに +1。起動時 0 から |
| `device_ms` | uint32 | その値を**測定した**時点の `millis()` |

`seq` が飛べば欠損、0 に戻れば再起動と判定する。`device_ms` で時刻合わせをするので、送信時刻ではなく測定時刻を入れること。

### 行の種類

```json
{"v":1,"type":"hello","device_id":"A","seq":0,"device_ms":12,"fw":"0.1.0"}
{"v":1,"type":"gsr","device_id":"A","seq":1,"device_ms":100,"adc":512}
{"v":1,"type":"ppg","device_id":"A","seq":2,"device_ms":120,"ir":84210,"red":79350}
{"v":1,"type":"status","device_id":"A","seq":3,"device_ms":130,"code":"max30102_not_found"}
```

| type | 追加フィールド | 送る頻度 |
| --- | --- | --- |
| `hello` | `fw`（任意、ファーム版数の文字列） | `setup()` 完了時に1回 |
| `gsr` | `adc`: int 0〜4095（Uno なら 0〜1023 の `analogRead(A0)` 生値） | **10 Hz** |
| `ppg` | `ir`: uint32（必須）、`red`: uint32（任意） | **50 Hz**（FIFOから読めた分だけ1サンプル1行） |
| `status` | `code`: 64文字以内、`detail`: 256文字以内（任意） | 異常時のみ |

`status.code` の推奨値: `max30102_not_found`（I²C初期化失敗）、`max30102_fifo_overflow`、`loop_overrun`（ループが周期に間に合わない）。

### やらないでほしいこと

- **Arduinoで平滑化・閾値判定・心拍計算をしない**（生値を出す。処理はPCで行い、生値は保存したい）
- 指が外れている／未装着の判定をしない（PC側で判定する）
- `Serial.println` でデバッグ文を混ぜない。混ぜたい場合は行頭を `#` にする（ブリッジが読み飛ばす）

### 最小の出力例（参考。ライブラリ初期化等は省略）

```cpp
const char* DEVICE_ID = "A";   // 端末Bでは "B"
uint32_t seq = 0;

void emitGsr(uint32_t t, int adc) {
  Serial.print(F("{\"v\":1,\"type\":\"gsr\",\"device_id\":\""));
  Serial.print(DEVICE_ID);
  Serial.print(F("\",\"seq\":")); Serial.print(seq++);
  Serial.print(F(",\"device_ms\":")); Serial.print(t);
  Serial.print(F(",\"adc\":")); Serial.print(adc);
  Serial.println(F("}"));
}
```

## 2. ブリッジ → PCサーバー（WebSocket）

- 接続先: `ws://<PCのIP>:8000/ws/device/<A|B>`（パスの端末IDと中身の `device_id` が違うと切断される）
- 100〜500 ms ごとに、たまった行をまとめて1メッセージ（1回で最大1000件）で送る

```json
{
  "v": 1,
  "device_id": "A",
  "boot_id": "A-1793232000000",
  "pi_received_unix_ms": 1793232000123,
  "records": [
    {"type":"gsr","seq":1,"device_ms":100,"adc":512},
    {"type":"ppg","seq":2,"device_ms":120,"ir":84210,"red":79350}
  ]
}
```

| キー | 必須 | 意味 |
| --- | --- | --- |
| `boot_id` | ○ | ブリッジがArduinoの起動を識別するID。`seq` が0に戻ったら新しいIDに変える |
| `pi_received_unix_ms` | 任意 | ブリッジ側の時刻（参考値。PCとの時計ずれがありうるので同期計算には使わない） |
| `records` | ○ | §1 の行から `v` と `device_id` を除いたもの |

サーバーは、受け取った records の検証に失敗した場合、エラーを1件返してそのメッセージを捨てる（接続は保つ）。PCサーバーが落ちている間はブリッジ側でバッファし、再接続後に送り直す（`tools/bridge.py` は最大60秒分を保持する）。

## 3. PC側での時刻合わせ（参考）

端末×`boot_id` ごとに `offset = min(PC受信時刻 − device_ms)` を推定し、`device_ms + offset` を測定時刻とみなす。最小値を使うのは、ネットワーク遅延がいちばん小さかったサンプルを基準にするため。誤差の上限は検証していない（spec §6.3 の「2秒以内」は未達成の目標）。

## 変更履歴

- v1（2026-10-29）: 初版
