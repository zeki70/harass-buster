# 自宅で動かす手順（メンバー向け）

GitHubから取得すれば、各自のPCでサーバーを立てて確認できる。Piがなくても、シミュレーターで画面と通信を試せる。

> 確認した範囲: 2026-11-05に、Windows＋Python 3.13で、新しく取得した状態からサーバーとシミュレーターの動作を確認した。**Piの実機、GPIO、Wi-Fi経由の通信、Windows以外のPCは未確認**。

通信の取り決めは [DEVICE_PROTOCOL.md](DEVICE_PROTOCOL.md)、配線と安全上の制約は [PROJECT_SPEC.md](PROJECT_SPEC.md) の§3を見る。

## 必要なもの

- Python 3.11以上とGitが入ったPC
- `zeki70/harass-buster` へのアクセス権（非公開リポジトリなので、オーナーからの招待が必要）
- Piで試すなら、PCとPiの両方がつながる2.4 GHzのWi-Fi（自宅のルーターかスマホのテザリング）

## 1. 取得とインストール

PowerShellで実行する。依存パッケージの容量は約400 MBある。

```powershell
git clone https://github.com/zeki70/harass-buster.git
cd harass-buster
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## 2. サーバーを起動する

```powershell
.venv\Scripts\python -m server.main --no-audio --debug
```

`--no-audio` はマイクを使わない設定で、センサーの確認ならこれでよい。`--debug` で端末デバッグ画面が使えるようになる（2人分の生の値が出るので、参加者のいる面談では付けない）。ターミナルは開いたままにする。止めるときは `Ctrl + C`。

ブラウザで次を開く。

| 画面 | URL |
| --- | --- |
| メイン | `http://localhost:8000` |
| 端末デバッグ | `http://localhost:8000/debug.html`（`--debug` のときだけ） |
| 本人画面 | `http://localhost:8000/me.html?person=A`（トークンは起動時のターミナルか `.env`） |
| 相談窓口（模擬） | `http://localhost:8000/desk.html`（`.env` の `HARASS_BUSTER_DESK_TOKEN` を入れる） |

## 3. Piなしで確認する

別のターミナルを開き、同じフォルダで実行する。

```powershell
.venv\Scripts\python -m tools.simulator
```

デバッグ画面で端末A・Bが「受信中」になり、`gsr` が約10 Hz、`ppg` が約50 Hzになれば成功。値は合成データ。

## 4. Piをつなぐ

ここから先は、自分のPCがサーバーになる。**PCのIPは人によって違う**ので、下の `<PCのIP>` は自分の値に置き換える。コードに書かれたIPも、そのまま使わない。

### 4.1 PCのIPを調べる

PCをWi-Fiにつないでから `ipconfig` を実行する。「Wireless LAN adapter Wi-Fi」の `IPv4 アドレス` を使う。

### 4.2 Windowsの受信を許可する

Piからの接続は、初期設定のファイアウォールで止まることがある。最初に一度だけ設定する。

1. `Win + X` を押し、「ターミナル（管理者）」を開く
2. プロンプトが `PS C:\WINDOWS\system32>` になっていることを確認する
3. 次を1行ずつ実行する

```powershell
Set-NetConnectionProfile -InterfaceAlias "Wi-Fi" -NetworkCategory Private
```

```powershell
New-NetFirewallRule -DisplayName "harass-buster 8000" -Direction Inbound -Protocol TCP -LocalPort 8000
```

```powershell
Set-NetFirewallRule -DisplayName "harass-buster 8000" -Profile Private -RemoteAddress LocalSubnet
```

3行目を忘れると、すべてのネットワークで8000番が開いたままになる。次の2行で `Private` と `LocalSubnet` が出ることを確認する。

```powershell
(Get-NetFirewallRule -DisplayName "harass-buster 8000").Profile
```

```powershell
(Get-NetFirewallRule -DisplayName "harass-buster 8000" | Get-NetFirewallAddressFilter).RemoteAddress
```

カフェや学校のWi-Fiをプライベートに設定しない。サーバーに本人確認はないので、同じネットワークの機器からは見える。

### 4.3 PiをWi-Fiにつなぐ

PiのコンソールでWi-Fiを設定する。Pi Zero Wは2.4 GHzだけに対応する。

```bash
sudo nmcli --ask dev wifi connect "<SSID>"
hostname -I
```

PCとPiのIPは、先頭の3つの数字が同じになることが多い（例: `192.168.1.10` と `192.168.1.23`）。

### 4.4 PiからPCに届くか確認する

サーバーを起動した状態で、Piで実行する。JSONが返れば成功。

```bash
curl http://<PCのIP>:8000/api/status
```

### 4.5 プログラムをPiへ送って起動する

リポジトリは非公開なので、Pi上で `git clone` するには認証が必要になる。PCから送るほうが簡単。PiのSSHを有効にしてから、PCのリポジトリのフォルダで実行する。

```bash
sudo systemctl enable --now ssh
```

```powershell
scp -r tools pi@<PiのIP>:~
```

Piで起動する。2台目は `--device B` にする。

```bash
cd ~
~/gsr-env/bin/pip install "websockets>=12"
~/gsr-env/bin/python -m tools.pi_node --device A --server ws://<PCのIP>:8000
```

`gsr-env` がないPiでは、Pythonの仮想環境を作ってから同じように実行する。自作のプログラムを使うときも、接続先を `ws://<PCのIP>:8000` に変える。

## 5. 確認する項目

デバッグ画面で確認する。同じWi-Fiの別の機器からは `http://<PCのIP>:8000/debug.html` で開ける。

- [ ] 端末が「受信中」になる
- [ ] `gsr` が約10 Hz、`ppg` が約50 Hz
- [ ] 欠損がほぼ0%
- [ ] 指を当てると `ppg` の波形に脈が見える
- [ ] 赤い行、黄色の行が出ない
- [ ] 電極から指を離すと、`gsr` がどの値になるか（11/5の記録では927〜931に張り付いていた。同じなら解析の除外ルールが正しく働く）
- [ ] 指を当て直したとき、`gsr` が落ち着くまで何秒かかるか

行をクリックすると、届いた全文とサーバーの応答が見える。「表示中をコピー」で共有できる。

## 6. うまくいかないとき

| 症状 | 確認すること |
| --- | --- |
| `No module named 'fastapi'` | `python` ではなく `.venv\Scripts\python` で実行する |
| `curl` が失敗する | 4.2の許可、PCのIP、サーバーの起動、同じWi-Fiにいるか |
| PCからPiへ `ping` が届かない | ルーターやスマホが、機器どうしの通信を遮断していないか。別のWi-Fiで試す |
| Piから `ping` が通らない | 問題ないことがある。Windowsは `ping` に応答しないことが多いので、`curl` で確認する |
| 接続時に `HTTP 403` | URLの端末IDが `A` か `B` か。トークンを設定した場合はトークンも確認する |
| `hello` だけで止まる | 画面の警告を確認する。`gsr`・`ppg` の送信処理が動いているか |
| 黄色や赤の行が出る | 行をクリックして、理由と届いた全文を見る |
| `*_not_found` が出る | 配線とI²Cアドレス（ADS1115は `0x48`、MAX30102は `0x57`）を確認する |
| 昨日まで動いたのに届かない | PCのIPが変わっていないか確認する |

## 7. 守ること

- **実際の職場の会話やデータを扱わない。** 当面は模擬1on1と合成データだけ
- **電極を人に着ける前に、安全確認を済ませる。** 未確認の電源や回路で試さない（PROJECT_SPEC.md §3）
- `data/`、録音、生体データ、`.env`、トークンをgitに入れない
- デバッグ画面には生の値が出る。模擬1on1では、参加者に見える場所で開かない
- プロトコルを変えるときは `v` を上げ、`DEVICE_PROTOCOL.md` の変更履歴に書き、全員に連絡する

録音の解析は、この手順では扱わない。使うときは README の「録音の解析」を見る。
