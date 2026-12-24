---
name: media-tools
description: 画像・音楽・動画・3D 形状の生成と、音声の書き起こし・要約で使う道具の選び方、呼び方、費用の枠、守秘の決まり。「画像を作って」「音楽」「BGM」「動画を作って」「3D モデル」「Tripo」「文字起こし」「書き起こし」「音声認識」「録音を要約」「transcribe」などで使う。音声認識のコードを書く・直すときにも使う。
---

# 生成と音声認識の道具

| やること | 使うもの | 呼び方 |
|---|---|---|
| 画像を作る | Codex の画像生成 (GPT Image) | Codex は組み込みの `imagegen`。Claude Code と Antigravity からは `codex exec` で Codex に頼む |
| 音楽を作る | Flow Music | API が無いので、本人の Chrome を Claude in Chrome で操作する |
| 動画を作る | Flow | API が無いので、本人の Chrome を Claude in Chrome で操作する |
| 人物などの 3D 形状を写真から得る | Tripo | Tripo Studio MCP |
| ちょっとした音声認識、音声の中身の要約や質問 | Antigravity の Gemini 4 Neon | `agy --model gemini-4-neon-low -p "<音声ファイルの絶対パス> を文字に起こして"`。音声を添付する引数は無く、指示文にパスを書けばエージェントが読む。Google AI Pro の枠の中で済む |
| 精度が要る長い録音の書き起こし | Gemini API の `gemini-3.5-transcribe` | 話者の区別か単語の時刻を付けるときは、1 回 30 分以下に分けて送る |
| 上の 2 つの枠を使い切ったときの音声認識 | macOS の音声認識 | `mac-transcribe <音声ファイル> [--timestamps]`。単語ごとの時刻が要るときは `--words` で JSON を出す。Mac の中だけで動き、費用もメモリもあまりかからない。話者の区別は無い |

- 音声認識に Whisper (openai-whisper、mlx-whisper、faster-whisper、whisper.cpp など) を使わない。新しく入れることも、既存のコードで呼ぶことも、うまくいかないときの逃げ道にすることもしない。Mac の中で済ませたいときや単語ごとの時刻が要るときは `mac-transcribe` を使う。
- Codex の画像生成は Codex の週の枠を使う。まとめて大量に作るときは、先に本人に聞く。
- Flow と Flow Music は、Google AI Pro を契約している仕事用アカウントで使う。CAPTCHA などのボット対策が出たら突破せずに止め、本人に渡す。
- Tripo で実在の人物を扱うときは、本人の書面の許可を前提にする。納品物は Web の Studio で非公開にしてから作り、書き出したファイルの AI 生成の識別子は消さない。寸法の正確さが要る使い方では、正解のデータと照らして確かめる。
- `gemini-3.5-transcribe` は Google Developer Program の月 10 ドルのクレジットから払う (Google の有料利用の決まりは AGENTS.md の「計算資源とストレージの使い分け」)。クレジットの範囲なら、使うたびの許可は要らない (2026-12-06 に本人が許可)。話者は番号で返るので、名前への置き換えと整形は、書き起こした文字だけを Claude に渡して行う。
- 取引先の会議の録音は、その取引先との守秘の取り決めを確かめてから送る。有料の Gemini API でも、要求は不正利用の監視のために 55 日間保存される。
