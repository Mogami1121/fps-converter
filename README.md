# FPS Converter (60fps Frame Interpolation)

Windows 用の Tkinter GUI ツール。FFmpeg の `minterpolate` フィルタを使って、
60fps 以下の動画を 60fps（または任意のFPS）に補完します。

## 前提ソフトウェア

このマシンで確認したところ、以下が未インストールでした。導入してから `run.bat` を起動してください。

### 1. Python 3.9 以降

`python --version` がバージョン番号を返さない場合は、Microsoft Store のスタブが
有効になっているだけで実体が未インストールです。

- 公式: <https://www.python.org/downloads/windows/>
- インストーラ実行時に **"Add python.exe to PATH"** を必ずチェック
- 確認: 新しい PowerShell を開いて `py -3 -V`

Python の `tkinter` は公式インストーラに同梱されているので追加導入は不要です。

### 2. FFmpeg (ffmpeg.exe / ffprobe.exe)

いずれかの方法でインストールします。

**方法 A: winget（推奨）**

```powershell
winget install Gyan.FFmpeg
```

インストール後、新しいシェルを開き直して `ffmpeg -version` で確認。

**方法 B: 手動配置**

1. <https://www.gyan.dev/ffmpeg/builds/> から `ffmpeg-release-essentials.zip` を取得
2. 解凍した `bin\ffmpeg.exe` と `bin\ffprobe.exe` を、本フォルダ
   `G:\code\fps-converter\` 直下にコピー
3. もしくは `bin\` サブフォルダにまとめて配置しても自動検出されます

## 使い方

1. `run.bat` をダブルクリック（または `py -3 fps_converter.py` を実行）
2. **入力動画** を選択 — 解像度・FPS・長さが自動表示されます
3. **出力先** を確認・調整（初期値は元ファイル名 + `_60fps`）
4. **目標FPS**（既定 60）と **品質プリセット** を選択
5. **変換開始** をクリック。進行状況バーで進捗が確認できます

### 品質プリセット

| プリセット | 説明 | 速度 |
| --- | --- | --- |
| `high (mci + aobmc)` | 動き補償あり、適応オーバーラップブロック | 遅い |
| `medium (mci + obmc)` | 動き補償あり、標準オーバーラップ | 中 |
| `fast (blend)` | フレームをブレンド | 速い |
| `fastest (dup)` | 単純複製（補完なし、FPSだけ揃える） | 最速 |

## エンコード設定

出力は `libx264` / CRF 18 / `preset medium` / 音声はストリームコピーで固定です。
変更したい場合は `fps_converter.py` の `build_ffmpeg_command` を編集してください。

## 既知の制限

- ハードウェアエンコード（NVENC など）は未対応。CPU で `libx264` を使用します。
- 入力FPSが目標FPS以上の場合は警告のみ。実行はされますが補完の意味はありません。
- 音声付き動画で、音声長と映像長がズレている素材ではA/V同期が崩れることがあります。

## ファイル構成

```
fps-converter/
├── fps_converter.py   # メインGUI
├── run.bat            # ランチャ
└── README.md
```
