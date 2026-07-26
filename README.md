# Simple Scenario Generator for Udemy Lecture

シナリオの入力情報から、キャラクタープロフィール、アウトライン、キャラクター画像、章・節本文を段階的に生成するパイプラインです。

アウトライン生成は次の2方式に対応しています。

- 固定構造: 入力で章数と一章あたりの節数を決めてからアウトラインを生成する
- ビート先行: 物語要件、ビート、プロット、シーン、章の順に構築し、必要なシーン数から構成を決める

設定ファイルの`beat_first_outline.enabled`で方式を切り替えます。固定構造とビート先行は
別のrunとして保存でき、生成後に構造・品質・APIコストを比較できます。

## 最初に選ぶ実行方法

| 目的 | 設定例 | 入力例 |
|---|---|---|
| 固定構造をモックで確認 | `examples/pipeline.config.json` | `examples/input.json` |
| ビート先行をモックで確認 | `examples/pipeline.beat-first.config.json` | `examples/input.json` |
| 固定構造をOpenAIで生成 | `examples/pipeline.openai.config.json` | JSONまたは自由記述 |
| ビート先行をOpenAIで生成 | `examples/pipeline.beat-first.openai.config.json` | JSONまたは自由記述 |

正式なJSON入力ではStep 01から開始します。自由記述入力ではStep 00で正式入力を生成し、
人間のレビュー後にStep 01へ進みます。OpenAI用サンプル設定ではStep 00とStep 01の
2か所でレビュー待ちになります。

`run-id`は1回のパイプライン実行を識別し、成果物を`output/<run-id>/`へ保存します。
固定構造とビート先行には異なる`run-id`を使用してください。

## 処理フロー

次の図は固定構造を中心に、Step 00、Step 01、本文生成、状態管理、HTML出力までの共通フローを
示します。ビート先行では図中のStep 02を、物語要件整理、ビート生成・監査、プロット構築・監査、
シーン集約・監査、章編成・監査、本文用アウトライン変換に置き換えます。Step 03以降は両方式で共通です。

```mermaid
flowchart TD
    IDEA[自由形式の企画メモ] --> S00[Step 00<br/>正式な企画入力JSON生成]
    S00 --> INPUT_REVIEW{企画入力を<br/>人間が確認・承認}
    INPUT_REVIEW -->|修正する| INPUT_ARTIFACT[Step 00成果物を編集]
    INPUT_ARTIFACT --> INPUT_REVIEW
    INPUT_REVIEW -->|承認してStep 01から再開| S01
    INPUT[既存の正式入力JSON・設定] --> S01[Step 01<br/>キャラクタープロフィール生成]
    S01 --> REVIEW{人物設定を<br/>人間が確認・承認}
    REVIEW -->|修正する| ARTIFACT[Step 01成果物を編集]
    ARTIFACT --> REVIEW
    REVIEW -->|承認してStep 02から再開| S02[Step 02<br/>章・節・サブセクションのアウトライン生成]
    S02 --> PLAN[(物語設計台帳<br/>状態遷移・伏線・因果債務)]
    PLAN --> OREVIEW[Step 02 Review<br/>構成評価・アウトライン修正]
    OREVIEW --> S03[Step 03<br/>基準画像・表情画像生成]
    S03 --> INIT[Step 04<br/>累積状態を初期化]
    INIT --> STATE
    INIT --> TARGET[次のサブセクションを選択]

    STATE[(累積シナリオ状態 v8<br/>実績状態・根拠付き状態変化・因果債務キュー)] --> PROMPT[本文プロンプト構築]
    TARGET --> PROMPT
    PROMPT --> GENERATE[サブセクション本文と<br/>state_updatesを生成]
    GENERATE --> CHECK{スキーマ・整合性・<br/>品質検証}

    CHECK -->|合格| UPDATE[永続情報を累積状態へ反映<br/>チェックポイント保存]
    CHECK -->|文字数下限だけ未達| SUPPLEMENT[生成済み本文を使って<br/>補完生成]
    SUPPLEMENT --> RECHECK{再検証}
    RECHECK -->|合格| UPDATE
    RECHECK -->|不合格| RETRY[通常の再試行戦略]
    CHECK -->|その他の不合格| RETRY
    RETRY -->|再試行枠あり| GENERATE
    RETRY -->|再試行枠を使い切った| FAILED[Step 04を失敗として終了]

    UPDATE --> STATE
    UPDATE --> MORE{未生成の<br/>サブセクションがあるか}
    MORE -->|ある| TARGET
    MORE -->|ない| MERGE[サブセクションを<br/>節本文へ結合]
    MERGE --> SREVIEW[Step 04 Review<br/>節全体の評価・修正]
    SREVIEW --> S05[Step 05<br/>セリフ表情タグ生成]
    S05 --> S06[Step 06<br/>HTML生成・リンクと画像パス検証]
    S06 --> OUTPUT[output/run-id/index.html 以下]

    subgraph LEGEND[凡例]
        LEGEND_HUMAN[人間による確認・編集]
        LEGEND_PROCESS[パイプラインの処理・判定]
        LEGEND_DATA[(入力・成果物・状態データ)]
    end

    classDef human fill:#fff3cd,stroke:#b58105,color:#4d3800,stroke-width:2px
    classDef process fill:#dbeafe,stroke:#2563eb,color:#172554,stroke-width:1.5px
    classDef data fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:1.5px

    class INPUT_REVIEW,INPUT_ARTIFACT,REVIEW,ARTIFACT,LEGEND_HUMAN human
    class S00,S01,S02,OREVIEW,S03,INIT,TARGET,PROMPT,GENERATE,CHECK,UPDATE,SUPPLEMENT,RECHECK,RETRY,FAILED,MORE,MERGE,SREVIEW,S05,S06,LEGEND_PROCESS process
    class IDEA,INPUT,PLAN,STATE,OUTPUT,LEGEND_DATA data
```

黄色は人間による確認・承認・編集、青色はパイプラインが自動実行する処理・判定、緑色は入力・
累積状態・生成成果物などのデータを表します。

Step 02 のアウトラインは、場面の順序だけでなく `story_plan` にプロットスレッド、伏線、
人物アークを保持します。各サブセクションの `planned_state_updates` は、本文で実現すべき
現在地、所持品、判明事項、関係変化、登場要素、伏線の提示・回収などを定義する契約です。
Step 02 Review は参照IDと時系列を検証し、Step 04 は実行済みの計画だけを
`state_after.plan_progress` に圧縮して次の生成単位へ渡します。

Step 04では、過去の本文全文を次のプロンプトへ連結しません。各サブセクションが返す
`state_updates`を累積状態へ反映し、現在地、所持品、判明事項、関係変化、登場済みの
エンティティ、未解決の伏線、直近状況の要約を次の生成へ渡します。さらに
`explanation_ledger`で明示済み概念、出来事で提示済みの主張、再言及禁止の結論を管理し、
後続サブセクションで同じ説明を繰り返さないようにします。

各サブセクションの `structural_budget` は、目標文字数だけでなくビート、シーン、状態変化、
主要判断、未解決要素、会話／叙述比率を指定します。本文生成後は `structure_metrics` と
実際のイベント・状態差分・本文比率を照合し、文字数だけを満たす引き延ばしを防ぎます。
本文検証は状態整合性、文章品質、構造予算、イベント実現のValidatorへ分割され、
生成、チェックポイント復元、レビューの各経路から共通の統合窓口を通して実行されます。
各永続的な状態変化は `state_change_evidence` に状態変化ID、対象フィールド、根拠イベントID、
実効イベントIDを記録します。検証済みの記録は累積状態v7の `state_change_history` へ統合され、
人物認識や関係変化などが何を根拠に発生したかを追跡できます。
ビートとプロットの監査後には `story-causal-debts.json` を生成し、判断の即時結果と
遅延結果、顕在化条件、期限、予定回収先、終了時の意図を固定します。意図的な未回収は
エラーにせず、`intentionally_open` として後続のシーン設計へ引き継ぎます。
本文生成時にはトレーサビリティからビートを実行時イベントIDへ変換し、累積状態v8の
`causal_debt_queue` を更新します。未払いと期限通過は生成を停止させず、実行状態と
`schedule_deviations` に記録します。
本文と内容レビューの完了後には独立した因果債務終了レビューを実行し、全債務が
どの状態で物語を終えたかを `causal-debt-ending-review.json` に記録します。
この工程はシナリオ本文や状態を修正しません。
終了レビューの前には `story-state-snapshot.json` を生成し、イベント、判断、情報開示、
状態差分、因果債務、構造メトリクス、話者・ブロック構造を意味状態として固定します。
本文テキストは固定対象外なので、後続の表現推敲だけを安全に許可できます。
終了レビュー後の独立した最終推敲工程は、既存ブロックの本文だけを修正して
`scenario-sections.final.json` を生成します。直後の状態不変Validatorが推敲前の
スナップショットと比較し、イベント、判断、情報開示、状態差分、因果債務、
話者・ブロック構造が変化した場合は失敗します。検証結果は
`final-polish-state-validation.json` に保存されます。

## シナリオの自動評価と修正

`scenario_review.enabled=true`にすると、アウトライン生成直後と節本文の結合直後に生成AIによる
評価・修正ステップを挿入します。

```json
{
  "scenario_review": {
    "enabled": true,
    "require_human_review": false
  }
}
```

アウトライン評価では企画上の事件順、登場時期、必須事項、抽象的・重複したイベントを検査し、
イベントIDと章節数を維持したまま具体的な出来事へ修正します。完成シナリオ評価では節全体を読み、
時系列、話者、人物らしさ、反復、場面進行、内部指示の混入、設定上の妥当性を検査して修正版を
出力します。評価結果は次の成果物に保存されます。

大規模なアウトラインを一度の応答で全面改稿すると章の欠落や番号崩れが起きるため、アウトライン
評価は「全体の物語設計台帳」1回と「章単位」のレビューに分割して実行します。章番号、節番号、
サブセクション番号、イベントIDは元のアウトラインを正としてコード側でも維持します。
章の検証に失敗した場合は、具体的な失敗理由を渡してその章だけを再試行します。成功済みの台帳と
章は`artifacts/outline-review-units/`から再利用されるため、後半章の失敗で前半章を再生成しません。

- `artifacts/step-02-review-outline.json`
- `artifacts/step-04-review-sections.json`

本文評価で原因がアウトラインにあると判定された場合は、自動的に曖昧な部分だけを隠して進まず、
Step 04 Reviewを失敗させます。評価内容を確認し、Step 02から再実行してください。
`require_human_review=true`の場合は各レビューステップの成功後に停止し、成果物を人間が確認してから
次のステップへ進めます。レビューは生成AI呼び出しを増やすため、処理時間とAPI利用量も増加します。

構造化出力では、計画由来のイベントIDと構造メトリクス、レビューで追加される
block ID、因果債務終了レビューの全債務骨格、最終推敲のblock ID対応を
アプリケーション側で決定論的に管理します。モデルは本文表現、修正内容、
因果債務が残す物語上の効果などの意味判断を担当します。

## 関連ドキュメント

- [PIPELINE.md](PIPELINE.md): パイプライン構成、設定、実行方法
- [IMAGE_GENERATION.md](IMAGE_GENERATION.md): 画像生成の設定、成果物、再開方法
- [SCENARIO_BODY_SPEC.md](SCENARIO_BODY_SPEC.md): シナリオ本文の生成仕様
- [SCENARIO_GENERATION_KNOWHOW.md](SCENARIO_GENERATION_KNOWHOW.md): シナリオ生成・画像生成のノウハウ集
- [requirements.md](requirements.md): 成果物と受け入れ条件

## 基本的な実行例

依存関係をインストールします。

```powershell
python -m pip install -r requirements.txt
```

mockプロバイダーで実行します。

```powershell
python run_pipeline.py `
  --config examples/pipeline.config.json `
  --input examples/input.json `
  --run-id mock-scenario-001
```

OpenAI APIで実行します。

```powershell
$env:OPENAI_API_KEY = "your-api-key"

python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/input.json `
  --run-id openai-scenario-001
```

ビート先行をOpenAI APIで実行します。

```powershell
python run_pipeline.py `
  --config examples/pipeline.beat-first.openai.config.json `
  --input examples/input.json `
  --run-id openai-beat-first-001
```

### 自由形式のアイデアから開始する（Step 00）

`--input`にはJSONだけでなく、文章、箇条書き、Markdownなどの自由形式ファイルを指定できます。
ファイルが`scenario_idea`と`character_overviews`を持つ正式なJSONでない場合、Step 00が
ファイル全文を企画メモとして読み込み、パイプライン用の入力JSONを生成します。例として
`examples/rough-idea.txt`を用意しています。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/rough-idea.txt `
  --run-id rough-idea-scenario-001
```

生成後はレビュー待ちで停止します。

```text
Run paused for review after: step-00-generate-planning-input
Review artifact: output/<run-id>/artifacts/step-00-generate-planning-input.json
```

成果物内の`input.scenario_idea`と`input.character_overviews`を確認し、必要なら直接編集します。
企画については題名、テーマ、前提、必須・禁止要素、構成条件を確認してください。固定構造では
章数と各章の節数、ビート先行では希望章数・章数上限・一章のシーン数上限・希望総文字数を扱います。
人物については
人数と役割だけでなく、外見、背景、性格、価値観、長所・短所、成長軸、話し方、人物関係、感情範囲、
表情ルールまで生成されるため、それぞれが企画意図に合っているか確認してください。
承認後は、元の自由形式ファイルと同じrun IDを指定してStep 01から再開します。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/rough-idea.txt `
  --run-id rough-idea-scenario-001 `
  --from-step step-01-generate-character-profiles
```

`--from-step step-01-generate-character-profiles`による再開をStep 00成果物への明示的な承認として
扱います。再開すると承認済みの企画入力が読み込まれ、Step 01で詳細な人物設定を生成した後、
もう一度人物設定のレビュー待ちで停止します。

自由形式入力を許可する設定は次のとおりです。OpenAI用サンプル設定では有効になっています。

```json
{
  "planning_input_generation": {
    "enabled": true,
    "require_review": true
  }
}
```

### 構成設定

従来の固定章節方式では、次の指定が引き続き必須です。

```json
{
  "target_length": {
    "chapter_count": 4,
    "sections_per_chapter": 3
  }
}
```

`beat_first_outline.enabled=true`では`target_length`自体を省略できます。構成上の
希望や上限がある場合だけ、次の項目を指定します。

```json
{
  "target_length": {
    "preferred_chapter_count": 4,
    "max_chapter_count": 6,
    "max_scenes_per_chapter": 4,
    "target_total_length": 30000
  }
}
```

`preferred_chapter_count`と`target_total_length`は達成義務ではありません。
`max_chapter_count`と`max_scenes_per_chapter`は上限として検証されます。既存入力との
互換性のため、ビート先行モードでも従来の二項目は受理しますが、章や節を水増しする
割当枠としては使用しません。

### Step 01の人物設定を確認・承認する

OpenAI設定では、Step 01で人物設定をAI生成した直後にパイプラインが正常終了ではなく
「レビュー待ち」として自動停止します。コンソールには次のように確認対象が表示されます。

```text
Run paused for review after: step-01-generate-character-profiles
Review artifact: output/<run-id>/artifacts/step-01-generate-character-profiles.json
```

確認対象のファイルは次のとおりです。

```text
output/<run-id>/artifacts/step-01-generate-character-profiles.json
```

次の手順で確認・承認します。

1. `character_profiles`に、意図した人数とキャラクターIDが含まれていることを確認します。
2. 性格、背景、成長軸、話し方、人物関係、外見、表情ルールを確認します。
3. 修正が必要なら、このJSONファイルを直接編集して保存します。
4. 内容を承認できたら、同じrun IDを指定してStep 02から再開します。

専用の対話式承認コマンドはありません。固定構造では
`--from-step step-02-generate-outline`による再開を明示的な承認として扱います。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/input.json `
  --run-id openai-scenario-001 `
  --from-step step-02-generate-outline
```

ビート先行では開始するStep 02の名前が異なります。

```powershell
python run_pipeline.py `
  --config examples/pipeline.beat-first.openai.config.json `
  --input examples/input.json `
  --run-id openai-beat-first-001 `
  --from-step step-02a-organize-story-requirements
```

再開時には、編集済みの人物設定をJSON Schemaで検証し、キャラクターID、人物関係の参照先、
利用可能な表情、優先表情、表情ルールの整合性も再検証します。不正な内容がある場合はStep 02へ
進まずエラーになるため、表示された項目を修正して同じコマンドを再実行してください。

自動生成を使わない場合は、設定ファイルで次のように指定します。

```json
{
  "character_profile_generation": {
    "enabled": false,
    "require_review": true
  }
}
```

## キャラクター初期設定

`examples/input.json`の`character_overviews`には、名前と概要だけでなく、本文・会話・画像生成で
維持したい人物設定を記述できます。

- 年齢、性別、所属・立場
- 外見、服装、基本ポーズ、画像生成用の補足
- 性格、価値観、長所、弱点、背景
- 主人公との関係、会話上の役割、成長軸
- 話し方、文の長さ、丁寧さ、一人称・二人称、口癖、禁止表現、セリフ例
- 他キャラクターとの関係、態度、呼び方
- 感情の範囲と状況別の表情ルール

これらはStep 01の構造化プロフィールへ引き継がれ、Step 03の画像プロンプトとStep 04の
本文プロンプトから参照されます。既存の簡易入力との互換性を保つため、追加項目は任意です。

参考スキーマに含まれていた監査作業固有の態度・疑念度・証拠厳格度・ヒント方針と、生成前には
確定しない画像ID・初登場シナリオIDは、汎用シナリオ生成への寄与が低いため採用していません。

## 固定構造とビート先行を比較する

同じ入力で両方式を実行し、構造、状態変化、イベント重複、因果関係、本文へのイベント反映、
シーン種別と場所の偏り、文章量、再試行、トークン、実行時間を比較できます。

`comparison-id`は比較一組のIDです。設定ファイルを指定して新規実行する場合、次のIDが
自動的に使われます。

| 用途 | 保存先 |
|---|---|
| 固定構造run | `output/<comparison-id>-fixed/` |
| ビート先行run | `output/<comparison-id>-beat-first/` |
| 比較レポート | `output/comparisons/<comparison-id>/` |

### レビューのない比較実行

正式なJSON入力とモック設定なら、両方式の実行からレポート生成まで一度に完了します。

```powershell
python compare_pipeline_modes.py `
  --input examples/input.json `
  --fixed-config examples/pipeline.config.json `
  --beat-first-config examples/pipeline.beat-first.config.json `
  --comparison-id mock-structure-comparison
```

### レビューがあるOpenAI実行

自由記述入力とOpenAI用サンプル設定では、比較CLIも各runのStep 00またはStep 01で停止します。
比較CLIはレビューの承認操作を代行しません。次の順序で進めます。

1. 比較CLIを実行し、固定構造とビート先行のStep 00成果物を生成する。
2. 両方の`step-00-generate-planning-input.json`を確認・編集する。
3. `run_pipeline.py`で両runをStep 01から再開する。
4. 両方の`step-01-generate-character-profiles.json`を確認・編集する。
5. 固定構造は`step-02-generate-outline`、ビート先行は
   `step-02a-organize-story-requirements`から再開して完了させる。
6. 完了済みrunを指定して比較レポートだけを生成する。

最初の実行:

```powershell
python compare_pipeline_modes.py `
  --fixed-config examples/pipeline.openai.config.json `
  --beat-first-config examples/pipeline.beat-first.openai.config.json `
  --input examples/compile-idea.txt `
  --comparison-id compile-compare
```

Step 00レビュー後の再開:

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/compile-idea.txt `
  --run-id compile-compare-fixed `
  --from-step step-01-generate-character-profiles

python run_pipeline.py `
  --config examples/pipeline.beat-first.openai.config.json `
  --input examples/compile-idea.txt `
  --run-id compile-compare-beat-first `
  --from-step step-01-generate-character-profiles
```

Step 01レビュー後の再開:

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/compile-idea.txt `
  --run-id compile-compare-fixed `
  --from-step step-02-generate-outline

python run_pipeline.py `
  --config examples/pipeline.beat-first.openai.config.json `
  --input examples/compile-idea.txt `
  --run-id compile-compare-beat-first `
  --from-step step-02a-organize-story-requirements
```

両run完了後の比較:

```powershell
python compare_pipeline_modes.py `
  --fixed-run output/compile-compare-fixed `
  --beat-first-run output/compile-compare-beat-first `
  --comparison-id compile-compare
```

比較レポートは`comparison-report.json`と`comparison-report.md`として保存されます。
診断指標は作品全体の優劣を自動決定するものではありません。作品としての評価は本文と
Markdownレポートを併せて判断してください。詳細は [PIPELINE.md](PIPELINE.md) を参照してください。

## 画像を維持してStep 02から再生成する

章構成、登場順、主要イベントなどのアウトラインを変更した場合は、同じrun IDを使って
Step 02から再実行します。キャラクター設定と画像生成条件を変更していなければ、既存の画像と
画像チェックポイントを再利用できるため、画像生成APIを再度呼び出す必要はありません。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/input.json `
  --run-id openai-scenario-001 `
  --from-step step-02-generate-outline
```

この実行ではStep 03も処理対象になりますが、次の条件を満たす画像は生成せずに読み込みます。

- 以前の生成時と同じrun IDを使用している
- `--force`を指定していない
- キャラクタープロフィールを変更していない
- 画像モデル、寸法、スタイル、品質などの画像生成設定を変更していない
- `assets/characters/`の画像と`artifacts/images/**/*.json`のチェックポイントが残っている

`trace.jsonl`に`image_checkpoint_loaded`または`expression_crop_checkpoint_loaded`があれば
既存画像が再利用されています。`image_generated`が記録された画像については、チェックポイントの
欠落または生成条件の変更が検出され、新しく生成されています。

`--force`は指定した開始位置以降の全ステップへ適用されます。Step 02からの実行に付けると
Step 03も強制実行となり、すべてのキャラクター画像が再生成されます。アウトラインと本文だけを
更新したい場合は付けないでください。新しいrun IDには既存runの画像チェックポイントがないため、
そのままでは画像を再利用できません。

ステップがすべてのリトライを使い切って失敗した場合、エラー情報に続いて、失敗したステップから
再開するコマンドを標準出力へ表示します。表示されたコマンドは元の`--config`、`--input`、
`--run-id`を維持し、`--from-step`だけを実際の失敗ステップへ設定します。成功済みの章、節、
サブセクション、画像などは各チェックポイントから再利用されます。

```text
次に実行するコマンド:
python run_pipeline.py --config examples/pipeline.openai.config.json --input examples/input.json --run-id openai-scenario-001 --from-step step-04-review-sections
```

アウトラインのイベントは、本文へ表示する内容を表す`description`と、進行管理専用の`event_id`に
分離されています。`phase-1-beat-2`のような`event_id`はセリフやナレーションへ出力せず、
達成状況だけを`state_updates.completed_event_ids`へ記録します。内部IDが本文へ混入した場合は
品質検証で不合格になります。この形式へ更新する前のアウトラインを持つrunは、Step 02から
再生成してください。

## 1セクションの文字数を変更する

本文は既定で1セクションを3つのサブセクションに分割し、サブセクションごとに
空白を除いて1,200文字を目標、850〜1,600文字を合格範囲として生成します。
生成後は従来どおり1つのセクションに結合されます。
各サブセクションで追加された場所、所持品、判明事項、関係、登場エンティティ、伏線は
構造化された累積状態へ反映されます。次の生成には過去の本文全文ではなく、この状態と
直近状況の短い要約を渡します。
文字数は設定ファイルの`scenario_body_generation`で変更できます。

```json
{
  "scenario_body_generation": {
    "subsections_per_section": 3,
    "target_characters": 1200,
    "min_characters": 850,
    "max_characters": 1600
  }
}
```

- `target_characters`: モデルへ指示する生成目標
- `min_characters`: 品質検証で合格とする文字数の下限
- `max_characters`: 空白を除いた文字数の上限
- `subsections_per_section`: 1セクションを生成するときの内部的な分割数

既定の最終セクションは3,000〜4,800文字が合格範囲となり、約3,600文字を
生成目標とします。`min_characters <= target_characters <= max_characters`になるよう設定します。

既存runのキャラクター設定・画像・アウトラインを維持し、変更後の文字数で本文だけを
再生成する場合は、同じrun IDを指定してStep 04から強制再実行します。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/input.json `
  --run-id openai-scenario-001 `
  --from-step step-04-generate-sections `
  --force
```

分量調整の考え方やAPI利用量への影響は
[SCENARIO_GENERATION_KNOWHOW.md](SCENARIO_GENERATION_KNOWHOW.md)を参照してください。
