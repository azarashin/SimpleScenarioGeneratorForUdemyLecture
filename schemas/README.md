# JSON Schema一覧

このディレクトリでは、シナリオ生成パイプラインの入出力を検証するJSON Schemaを管理します。

## 成果物スキーマ

- `input.schema.json`: シナリオの入力データ
- `ai-pipeline-input.schema.json`: Step 00がStructured Outputsで生成する企画入力
- `ai-character-profiles.schema.json`: Step 01がStructured Outputsで生成する詳細人物設定
- `character-profiles.schema.json`: 登場人物プロフィール
- `scenario-outline.schema.json`: シナリオアウトライン
- `story-requirements.schema.json`: 入力から抽出した、変更してはならない物語要件
- `story-beats.schema.json`: 章・節へ編成する前の状態変化の列
- `story-causal-gaps.schema.json`: 隣接する主要ビート間の因果ギャップ監査
- `story-causal-debts.schema.json`: 判断から遅れて現れる結果の顕在化・回収計画
- `causal-debt-runtime.schema.json`: 本文生成中の因果債務実行キュー
- `causal-debt-ending-review.schema.json`: シナリオ終了時の全因果債務の最終分類
- `story-state-snapshot.schema.json`: 内容レビュー後に固定する物語意味状態
- `final-polish-state-validation.schema.json`: 最終推敲後の状態不変検証結果
- `story-plot.schema.json`: 監査済みビートの因果構造とプロットスレッド
- `story-design.schema.json`: プロット監査後に確定する物語全体設計
- `character-interaction-dynamics.schema.json`: ビート単位の人物間心理力学とシーン・本文向け共通定義
- `story-beat-review.schema.json`: ビート候補の意味監査報告
- `story-plot-review.schema.json`: プロットの意味監査報告
- `story-scenes.schema.json`: 監査済みビートを集約したシーン列
- `story-scene-review.schema.json`: シーン構成の意味監査報告
- `story-chapters.schema.json`: 監査済みシーンを状態変化で編成した章構成
- `story-chapter-review.schema.json`: 章境界と章間因果の意味監査報告
- `scenario-outline-traceability.schema.json`: 章・シーン・ビートと本文用番号の対応表
- `scenario-sections.schema.json`: 章・節ごとのシナリオ本文
- `dialogue-expression-tags.schema.json`: セリフ単位の話者・表情タグ
- `character-image-assets.schema.json`: キャラクター画像アセット
- `rendered-html-pages.schema.json`: 章・節HTMLの生成結果
- `dialogue-speaker-image-rendering.schema.json`: セリフと話者画像の表示対応
- `common.schema.json`: 複数スキーマで使用する共通定義

## ステップ入出力スキーマ

- `step-00-generate-planning-input.schema.json`
- `step-01-generate-character-profiles.schema.json`
- `step-02-generate-outline.schema.json`
- `step-02a-organize-story-requirements.schema.json`
- `step-02b-generate-story-beats.schema.json`
- `step-02b0-realize-story-requirements.schema.json`
- `step-02b1-detect-causal-gaps.schema.json`
- `step-02b2-interpolate-story-beats.schema.json`
- `step-02c-review-story-beats.schema.json`
- `step-02d-build-story-plot.schema.json`
- `step-02e-review-story-plot.schema.json`
- `step-02e1-plan-causal-debts.schema.json`
- `step-02f-finalize-story-design.schema.json`
- `step-02f1-plan-character-interaction-dynamics.schema.json`
- `step-02g-assemble-story-scenes.schema.json`
- `step-02h-review-story-scenes.schema.json`
- `step-02i-assemble-story-chapters.schema.json`
- `step-02j-review-story-chapters.schema.json`
- `step-02k-convert-to-scenario-outline.schema.json`
- `step-03-generate-character-images.schema.json`
- `step-04-generate-sections.schema.json`
- `step-04a-snapshot-story-state.schema.json`
- `step-04b-review-causal-debt-endings.schema.json`
- `step-04c-final-polish.schema.json`
- `step-04d-validate-final-polish-state.schema.json`
- `step-05-generate-dialogue-tags.schema.json`
- `step-06-render-html.schema.json`

各 `step-*.schema.json` は、そのステップの `input` と `output` に必要なキーと型を定義します。

## 適用方法

1. 各ステップの実行前に `input` を検証します。
2. 各ステップの実行後に `output` を検証します。
3. 検証に失敗した場合、後続ステップは実行しません。

JSON Schemaへの適合だけでは、登場人物や時系列などの意味的な整合性までは保証できません。
そのため、パイプラインではスキーマ検証後に整合性・品質検証も実施します。

## ビート先行アウトラインの中間成果物

ビート先行方式では、次の順に中間成果物を生成します。

```text
story-requirements
  → story-beats（主要ビート）
  → story-causal-gaps
  → story-beats（主要＋補助ビート）
  → story-plot
  → story-design
  → character-interaction-dynamics
```

- `story-requirements` は入力由来の必須・禁止事項と希望条件を保持します。AIが創作した展開を要件として追加しません。
- `story-beats` は一つの意味ある状態変化を一ビートとして保持し、章・節・シーン番号を持ちません。
- 各ビートは `beat_level` で `major`（物語の方向を変える主要ビート）または
  `supporting`（因果を補強する補助ビート）に分類します。主要ビートの
  `parent_major_beat_id` は `null`、補助ビートは寄与先となる主要ビートIDを
  必ず指定します。
- 補助ビートは `source_gap_ids` に補間元の因果ギャップIDを保持します。
  主要ビートの `source_gap_ids` は空配列です。
- 各ビートは `scene_functions` に、場面化に必要な兆候・認識・対立・選択・
  実行・直後結果を宣言します。`story-scenes` の `beat_realizations` が
  これらを分担するため、一つのビートを複数シーンへ展開できます。
- 各ビートの `character_states` は、その局面に参加する全人物について目的、
  恐れ、信念、盲点、既知情報、誤認、支持選択、個人的代償、合理的根拠を
  保持します。`participating_character_ids`との完全一致を意味検証します。
- `scenario-sections.state_updates` は説明重複台帳への差分として
  `explained_concepts`、`demonstrated_claims`、`forbidden_restatements` を任意で返します。
  差分は累積状態の `explanation_ledger` へ重複なく統合されます。
- `scenario-sections.state_updates.state_change_evidence` は、永続的な状態差分ごとに
  一意な状態変化ID、対象状態フィールド、説明、根拠イベントID群、実効イベントIDを保持します。
  検証済みの記録は累積状態の `state_change_history` へ統合されます。
- 累積シナリオ状態v8の `causal_debt_queue` は、因果債務計画のビートIDを
  トレーサビリティのイベントIDへ変換し、`scheduled`、`pending`、`manifested`、
  `resolved` の実行状態と非停止の期限超過記録を保持します。
- `scenario-outline.subsections[].structural_budget` は、文字数、ビート数、シーン数、
  会話／叙述比率、状態変化数、主要判断数、未解決要素数の生成予算を保持します。
  `scenario-sections[].structure_metrics` は、本文で実現したシーン・状態変化・主要判断の
  件数を報告し、生成後Validatorが計画値および本文から算出した値と照合します。
- `story-plot` はビート間の因果、プロットスレッド、クライマックス、要件充足状況を保持します。
- `story-design` は監査済みプロットを基に、テーマ、人物アーク、伏線、情報開示、連続性、シーン編成条件を確定します。章・シーンそのものは後続工程で生成します。
- `character-interaction-dynamics` は、人物間の相互依存、心理的圧力、誤認、開示境界、期待する心理・関係変化をビート単位で保持します。会話ターン数や具体的な発言順は保持しません。
- `scenario-outline.subsections[].psychological_focus` は、親シーンの人物間力学から
  本文生成に必要な対象人物、会話導入、表現経路、未開示内容、期待変化だけを
  該当ビートへ局所化します。

スキーマだけでは、別成果物に記載されたIDが実在するか、因果関係が循環していないか、必須要件がすべて網羅されているかまでは検証できません。これらは中間成果物間の意味検証で扱います。

実運用に近い規模のJSON構造は、`examples/beat-first/` のゴールデンサンプルを参照してください。

- `story-requirements.json`
- `story-beats.reviewed.json`
- `story-plot.reviewed.json`
- `story-design.json`

これらは同一作品の連続した中間成果物であり、`tests/test_beat_first_schemas.py` でスキーマ適合と基本的な相互参照を検証します。

成果物間の正式な意味検証は `pipeline.beat_first_validation` が担当します。

- `collect_beat_first_validation_issues(...)`: 全問題を構造化された一覧として返す
- `validate_beat_first_artifacts(...)`: 問題がある場合に `BeatFirstValidationError` を送出する

検証問題はエラーコード、成果物名、JSONパス、対象ID、メッセージを保持します。これにより、パイプラインの停止判定だけでなく、将来の局所再生成や修正プロンプトにも同じ検証結果を利用できます。
