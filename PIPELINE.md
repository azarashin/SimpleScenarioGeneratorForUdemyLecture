# 最小パイプライン実行ガイド

## 概要

このプロジェクトには、ステップ実行エンジン上に構築した最小構成のシナリオ生成パイプラインがあります。

現在実装されているステップは次のとおりです。

- `step-01-generate-character-profiles`: 登場人物プロフィール生成
- `step-02-generate-outline`: シナリオアウトライン生成
- `step-02-review-outline`: 企画整合性を評価し、具体的なアウトラインへ修正（任意）
- `step-03-generate-character-images`: キャラクター基本画像・表情差分生成
- `step-04-generate-sections`: 章・節本文生成
- `step-04-review-sections`: 節全体の自然さ・連続性を評価して修正（任意）
- `step-05-generate-dialogue-tags`: セリフ単位の話者・表情タグ生成
- `step-06-render-html`: 目次・章・節HTMLと話者画像表示の生成

## ビート先行前半パイプライン

`beat_first_outline.enabled=true`の場合は、固定章節方式のStep 02以降へ進まず、人物プロフィール生成後に次の工程を実行します。

このモードでは入力の`target_length`を省略できます。指定する場合は
`preferred_chapter_count`、`max_chapter_count`、`max_scenes_per_chapter`、
`target_total_length`を使用します。希望値は生成数の達成義務ではなく、上限値だけを
章監査後に強制します。固定構造モードでは従来どおり`chapter_count`と
`sections_per_chapter`が必須です。

- `step-02a-organize-story-requirements`: 入力由来の物語要件を整理
- `step-02b-generate-story-beats`: 章節番号のない主要ビートの骨格を生成
- `step-02b1-detect-causal-gaps`: 隣接する主要ビート間の不足前提を監査
- `step-02b2-interpolate-story-beats`: ギャップを根拠に必要最小限の補助ビートを補間
- `step-02c-review-story-beats`: ビート候補を意味監査し、統合・削除・追加・修正
- `step-02d-build-story-plot`: 監査済みビートから因果構造とプロットスレッドを構築
- `step-02e-review-story-plot`: 因果、選択、代償、クライマックス、解決を意味監査
- `step-02e1-plan-causal-debts`: 判断と不可逆結果から遅延結果・顕在化条件・回収先を計画
- `step-02f-finalize-story-design`: 人物アーク、伏線、情報開示、連続性を含む物語全体設計を確定
- `step-02f1-plan-character-interaction-dynamics`: ビート単位の人物間利害、心理的圧力、誤認、開示境界を計画
- `step-02g-assemble-story-scenes`: 監査済みビートを描写可能なシーンへ集約
- `step-02h-review-story-scenes`: シーンの重複、分割、参加理由、結果描写を意味監査
- `step-02i-assemble-story-chapters`: 監査済みシーンを状態変化のまとまりで章へ編成
- `step-02j-review-story-chapters`: シーンの所属、順序、章境界、章間因果を意味監査
- `step-02k-convert-to-scenario-outline`: 監査済み章・シーンを既存の本文生成用アウトラインへ決定的に変換

02kの変換後は、既存のStep 03画像生成、Step 04本文生成、Step 05会話タグ、
Step 06 HTML出力へ接続します。`scenario_review.enabled=true`の場合は、
Step 04直後の本文レビューも実行します。一シーンを一節、
シーン内の各ビート実現を一サブセクションとして扱います。一つのビートは
`scene_functions`を分担する複数シーンへ展開できますが、同じ機能を複数回
実現することはできません。各ビートの`character_states`には、参加人物ごとの
目的、恐れ、信念、盲点、既知情報、誤認、支持選択、個人的代償、判断の合理的
根拠を保持し、本文生成時の局面別拘束条件として使用します。本文生成完了時には
追跡表と照合し、全ビート実現イベントが順番どおり一度ずつ完了したことを
検証します。さらに各サブセクションの`planned_state_updates`について、
情報開示、関係変化、プロットスレッドの開始・解決、結果状態の要約が本文の
`state_updates`へ反映されたことを検証します。節結合後や本文レビュー後にも
同じ契約を再検証し、最終累積状態ではイベント、伏線、人物アーク、未解決
スレッドを物語全体設計と照合します。

ビートファースト方式では、Step 04本文生成と任意の本文内容レビューが完了した後に
`step-04a-snapshot-story-state` で物語状態を固定し、その後
`step-04b-review-causal-debt-endings` を実行します。これらの工程は本文や状態を変更せず、
最終 `causal_debt_queue` と完了イベントIDを監査して
`causal-debt-ending-review.json` を出力します。各債務には最終実行状態、終了分類、
要約、物語上の残存効果、根拠イベントID、スケジュール逸脱を記録します。

`story-state-snapshot.json` は、内容レビュー後の次の意味契約を固定します。

- 完了イベントIDと順序
- 状態変化IDおよび各節の完全な `state_updates`
- 判明済み情報
- 因果債務に対応する計画判断
- 最終 `causal_debt_queue`
- `structure_metrics`
- ブロックID、種別、話者

本文テキスト自体はスナップショットに含めないため、表現だけの推敲は可能です。
固定対象を正規化したSHA-256 `semantic_fingerprint` を保存し、改ざんされた
スナップショットも検出します。将来の最終推敲後は同じ入力から再構築した状態と比較し、
イベント、判断、情報開示、状態差分、因果債務、話者、ブロック構造の変更を失敗にできます。

因果債務終了レビューの後に、独立した
`step-04c-final-polish` を実行します。この工程がモデルへ渡す変更対象は
各ブロックの本文だけです。ブロックの追加、削除、統合、分割、並べ替え、
話者変更は許可せず、読みやすさ、リズム、人物の話し方、説明重複だけを調整します。
推敲済み本文は `scenario-sections.final.json` に保存します。

直後の `step-04d-validate-final-polish-state` は、推敲済み本文から意味状態を
再構築して `story-state-snapshot.json` と比較します。イベント、判断、情報開示、
状態差分、因果債務キュー、構造メトリクス、話者・ブロック構造のいずれかが
変化していればパイプラインを停止します。本文テキストだけの変更は許可し、
成功結果を `final-polish-state-validation.json` に保存します。

未払い債務は失敗ではありません。計画どおりの `intentionally_open`、
`expired_unrealized`、`superseded`、または計画外の `unplanned_open` として記録できます。
全債務IDの網羅、最終キューとの実行状態一致、完了済み根拠イベントだけの参照、
回収済み債務の回収イベント記録を満たさない場合だけ終了レビューを失敗させます。

`story-causal-debts.json` は、各判断または不可逆結果について、即時結果と遅延結果、
最早顕在化ビート、期限、構造化された顕在化条件、予定回収ビート、影響する状態、
終了時の予定状態を保持します。回収予定がない債務は
`planned_ending_status=intentionally_open` として正常に計画できます。Validatorは未払い自体を
失敗にせず、債務源の欠落、未知ビート参照、発生元より早い顕在化、最早時点より早い回収、
期限後の回収、終了予定と回収先の矛盾を拒否します。因果債務計画は物語全体設計と
シーン生成・レビューへ渡され、場面化による早すぎる回収や回収先の忘却を防ぎます。

構造化出力の停止リスクを抑えるため、機械的に決まる構造はアプリケーションが所有します。
因果ギャップ補間では、モデルは各`gap_id`に必要な補助ビート内容だけを生成します。
主要ビートはモデルに再出力させず、元のオブジェクトをそのまま保持して、アプリケーションが
対象となる主要ビート間へ補助ビートを挿入します。補助ビートのID、階層、親主要ビート、
原因ギャップIDもアプリケーションが設定します。
後続のビートレビューも同じ境界を使用します。モデルは`gap_id`別の修正済み補助ビートと
レビュー報告だけを返し、主要ビートの再出力・修正は行いません。修正を適用した成果物に
blocking issueが残らない場合は`passed=true`とし、アプリケーションが主要ビートと再結合して
完全な`story-beats`を検証します。
本文生成では計画由来の完了イベントID、構造メトリクス、block IDを復元し、
内容レビューでは指摘ブロックへの差分だけを適用して追加block IDを採番します。
因果債務終了レビューでは、債務ID、実行状態、終了分類、根拠イベントID、
スケジュール逸脱を計画と最終キューから組み立て、モデルは各債務の要約と
物語上の残存効果だけを評価します。最終推敲では節ごとのblock IDを
レスポンススキーマの必須固定キーにして、モデルによるID転記を不要にします。

```text
output/<run-id>/artifacts/story-requirements.json
output/<run-id>/artifacts/story-beats.major.json
output/<run-id>/artifacts/story-causal-gaps.json
output/<run-id>/artifacts/story-causal-debts.json
output/<run-id>/artifacts/story-state-snapshot.json
output/<run-id>/artifacts/causal-debt-ending-review.json
output/<run-id>/artifacts/scenario-sections.final.json
output/<run-id>/artifacts/final-polish-state-validation.json
output/<run-id>/artifacts/story-beats.draft.json
output/<run-id>/artifacts/story-beat-review.json
output/<run-id>/artifacts/story-beats.reviewed.json
output/<run-id>/artifacts/story-plot.draft.json
output/<run-id>/artifacts/story-plot-review.json
output/<run-id>/artifacts/story-plot.reviewed.json
output/<run-id>/artifacts/story-design.json
output/<run-id>/artifacts/character-interaction-dynamics.json
output/<run-id>/artifacts/story-scenes.draft.json
output/<run-id>/artifacts/story-scene-review.json
output/<run-id>/artifacts/story-scenes.reviewed.json
output/<run-id>/artifacts/story-chapters.draft.json
output/<run-id>/artifacts/story-chapter-review.json
output/<run-id>/artifacts/story-chapters.reviewed.json
output/<run-id>/artifacts/scenario-outline.json
output/<run-id>/artifacts/scenario-outline-traceability.json
```

ローカルの決定的モックで実行する例です。

```powershell
python run_pipeline.py `
  --config examples/pipeline.beat-first.config.json `
  --input examples/input.json `
  --run-id beat-first-sample
```

途中から再開する場合も通常の`--from-step`を使用します。

Step 04のサブセクションチェックポイントを再利用するときは、保存済みの
`state_after`を直前の累積状態と本文出力から再計算します。再計算結果が一致
しないチェックポイントは破棄し、そのサブセクションを再生成します。

```powershell
python run_pipeline.py `
  --config examples/pipeline.beat-first.config.json `
  --input examples/input.json `
  --run-id beat-first-sample `
  --from-step step-02d-build-story-plot
```

`require_human_review=true`の場合は、章監査と全成果物間検証が成功した後、
02kの本文用アウトライン変換へ進む前に停止します。

Step 06を単独で実行する場合、メモリ上にないStep 01〜05の生成結果は
`artifacts/step-NN-*.json` から自動的に読み込まれます。画像マニフェストのパスは
runディレクトリを基準に解決され、HTML生成前に画像ファイルの存在が確認されます。
HTMLは `output/<run-id>/index.html` と `chapter-N/` 以下へUTF-8で原子的に
書き込まれ、runディレクトリ外を指すパスは拒否されます。
書き込み後は全ページのローカルリンクと画像パスをページ位置から解決し、リンク切れ、
画像欠損、runディレクトリ外参照が1件でもあればStep 06は失敗します。

シナリオ本文の生成契約は `SCENARIO_BODY_SPEC.md`、会話量を増やすための考え方と調整方法は
`SCENARIO_GENERATION_KNOWHOW.md` を参照してください。
画像生成の設定、実行例、成果物、再開方法は `IMAGE_GENERATION.md` を参照してください。

## 自由形式の企画入力とStep 00

`--input`で指定したファイルが正式な入力JSONでない場合、その全文を自由形式の企画メモとして
読み込みます。`planning_input_generation.enabled=true`のとき、OpenAI Structured Outputsと
`schemas/ai-pipeline-input.schema.json`を使って`scenario_idea`と詳細な
`character_overviews`を生成します。人物ごとに外見、背景、性格、価値観、長所・短所、成長軸、
話し方、人物関係、感情範囲、表情ルールまで生成し、Step 01へ引き継ぎます。

成果物は`artifacts/step-00-generate-planning-input.json`へ保存され、`require_review=true`なら
レビュー待ちで停止します。内容を確認・修正後、同じ入力ファイルとrun IDを指定し、
`--from-step step-01-generate-character-profiles`で明示的に承認・再開します。既存の正式な
`input.json`を指定した場合、Step 00はパイプラインへ挿入されません。

## キャラクター入力とStep 01

`examples/input.json`の`character_overviews`には、最低限のID・名前・役割・概要に加え、
年齢、立場、外見、服装、人物像、背景、成長軸、口調、セリフ例、人物間関係、表情ルールを
指定できます。Step 01はこれらを`character_profiles`へ構造を保って変換します。

画像生成は外見・服装・基本ポーズ・画像用補足を参照し、本文生成は性格、価値観、長所短所、
背景、成長軸、口調、禁止表現、セリフ例、人物間関係を参照します。`emotion_range`は全16表情の
画像生成範囲を削らず、本文中で優先的に使用する表情の範囲として扱います。

`character_profile_generation.enabled=true`の場合、Step 01はOpenAI Structured Outputsと
`schemas/ai-character-profiles.schema.json`を使って詳細プロフィールを生成します。
`require_review=true`なら、成果物の保存後に正常なレビュー待ち状態として停止します。

```text
output/<run-id>/artifacts/step-01-generate-character-profiles.json
```

確認・修正後、`--from-step step-02-generate-outline`で再開します。再開時は編集済み成果物を
専用スキーマとパイプライン整合性規則で再検証してからアウトライン生成へ進みます。

## Step 02の登場人物計画

Step 02は全キャラクターを全節へ一律に割り当てません。主人公と主要な相棒を導入の中心に置き、
師匠、捜査役、ライバル、友人、敵対者などを役割に応じて段階的に初登場させます。
`第5話`、`第1〜4章`、`chapter 3`のような範囲が人物の役割に書かれている場合、その章以外へは
登場させません。1節の参加人数は序盤から終盤へ2人、3人、4人、5人を目安に増やします。

Step 04の本文プロンプトへ渡す人物プロフィールも、その節の`participating_characters`だけに
限定します。まだ登場していない人物の設定が本文へ混入することを防ぎます。

## 画像生成設定

画像生成は `ImageGenerationProvider` を介して実行します。`mock` は外部APIを呼び出さず、
ローカル実行とテスト用の決定的なPNG画像を返します。`openai` はOpenAI Image APIへ接続します。

```json
{
  "image_generation": {
    "provider": "mock",
    "model": "chat-gpt-image-2",
    "width": 1024,
    "height": 1024,
    "expression_sheet_width": 2048,
    "expression_sheet_height": 2048,
    "style_preset": "anime",
    "quality": "high",
    "output_format": "png",
    "timeout_seconds": 300,
    "api_key_env": "OPENAI_API_KEY"
  }
}
```

`width` と `height` は基準画像、`expression_sheet_width` と
`expression_sheet_height` は4×4表情シートの寸法です。表情画像はシートを16等分した寸法になります。
既定値では基準画像が1024×1024、表情シートが2048×2048、各表情が512×512です。
画像APIはキャラクターごとに基準画像と表情シートの計2回呼び出され、16枚の表情画像はローカルで切り出します。

実画像の生成には `provider` を `openai` に変更し、`api_key_env` で指定した環境変数へAPIキーを
設定します。基本画像はOpenAI Image APIの生成エンドポイント、表情差分は基本画像を参照する編集
エンドポイントを使用します。設定名 `chat-gpt-image-2` はAPI呼び出し時に公式モデルID
`gpt-image-2` へ変換されます。

```powershell
$env:OPENAI_API_KEY = "your-api-key"
```

画像成果物の保存前には、キャラクターIDと表情の網羅性、相対パスの安全性、ファイルの存在、
PNG・JPEG・WebP形式、拡張子、画像寸法を検証します。不完全または破損した画像がある場合、
`step-03-generate-character-images.json` は保存されません。

各画像の生成完了時に `artifacts/images/<character-id>/<image-name>.json` へチェックポイントを
保存します。再試行・再開時は、生成条件ハッシュと画像SHA-256が一致する画像を再利用し、欠落、
改変、設定変更のある画像だけを再生成します。`--force` 指定時は全画像を再生成します。

## テキスト生成設定

テキスト生成は `TextGenerationProvider` を経由します。ローカル実行とテストでは決定的なモック実装を利用できます。

接続設定は `text_generation` に記述します。APIキーそのものを設定ファイルへ保存せず、
APIキーを格納する環境変数名だけを指定してください。

```json
{
  "text_generation": {
    "provider": "mock",
    "model": "gpt-4.1-mini",
    "timeout_seconds": 60,
    "step_timeout_seconds": {
      "step-02f1-plan-character-interaction-dynamics": 600
    },
    "api_key_env": "TEXT_GENERATION_API_KEY"
  }
}
```

`timeout_seconds` は通常の共通値です。入力・出力が特に大きいStepだけ待機時間を
延長する場合は、`step_timeout_seconds` にStep名と秒数を指定します。未指定のStepは
共通値を使用します。

PowerShellで環境変数を設定する例です。

```powershell
$env:TEXT_GENERATION_API_KEY = "your-api-key"
```

OpenAI Responses APIを使用する場合は、`requirements.txt` の依存関係をインストールし、
`text_generation.provider` を `openai` に変更します。OpenAI用の設定例は
`examples/pipeline.openai.config.json` にあります。

## シナリオ本文生成

セクション生成プロンプト`v2`は、アウトラインの各セクションに対して個別にレンダリングされます。
プロンプトには次の情報が含まれます。

- シナリオアイデア
- 登場人物プロフィール
- 対象の章とセクション
- 前セクションから引き継いだ状態
- 発言可能なキャラクターID
- 出力JSON Schema
- ナレーション、セリフ数、文字数などの品質条件

各セクションはアウトライン内のサブセクション順に生成されます。サブセクション単位で
スキーマ・整合性・品質検証とチェックポイント保存を行い、最後に1セクションへ結合します。

```json
{
  "scenario_body_generation": {
    "subsections_per_section": 3,
    "target_characters": 1200,
    "min_characters": 850,
    "max_characters": 1600,
    "require_event_mentions": true
  }
}
```

文字数とセリフ数はサブセクション単位の設定です。文字数は空白を除いて計測し、
セリフ数は `type=dialogue` のブロック数です。
本文が文字数下限だけを満たさない場合は、生成済みJSONを材料に1回の補完生成を行います。
既存の展開を維持しながら反応・行動・因果・場面遷移を加筆し、補完後に同じ品質検証を
再実行します。補完で解決しない場合は通常の再試行戦略へ進みます。

アウトラインは `story_plan` にプロットスレッド、伏線、人物アークを保持し、各
`subsection.planned_state_updates` に本文で実現すべき状態差分を定義します。Step 02 Review は
IDの参照と時系列（open/plant/turn より後に resolve/payoff）を検証・修正します。Step 04 は
この予定差分を本文生成の契約として使い、チェックポイントの `state_after.plan_progress` には
実行済みイベント、未解決スレッド、提示済み伏線、人物変化だけを圧縮して引き継ぎます。
Step 02 Reviewは巨大なアウトラインを一括再出力せず、全体台帳を先に生成してから章単位で
具体化します。各章の番号・節数・サブセクション数・イベントIDは入力構造から復元されます。

各サブセクションは本文とともに `state_updates` を返します。場所、所持品、判明事項、
関係変化、新しく登場した人物・場所・組織・物・概念、未解決／解決済みの伏線、次の生成に
必要な短い要約を累積状態へ反映します。次のプロンプトには全本文ではなく、この累積状態と
直近状況の要約を渡すため、過去の設定を維持しながらコンテキスト増大を抑えます。
累積状態v6の `explanation_ledger` は、明示済み概念、出来事で提示済みの主張、以後の
明言を禁止する結論を区別して保持します。各サブセクションは新規項目だけを
`state_updates`へ返し、既登録概念の再説明や禁止済み結論の本文中での再言及を検証で拒否します。

アウトラインはサブセクション数と同数の固有イベントを持ち、イベントの循環再利用を禁止します。
イベントは内部管理用の`event_id`と物語内容を表す`description`に分離します。本文では
`description`の意味を自然に描写し、`event_id`は`state_updates.completed_event_ids`だけに記録します。
内部IDがナレーションやセリフへ露出した場合は検証エラーになります。
各サブセクションには`start_state`、`state_change`、`end_state`、`must_not_repeat`があり、直前の
完了状態から新しい変化を起こすことを要求します。累積状態v3は`current_subsection`も保持します。
完了済みイベントを再び対象にした場合や、直前とほぼ同じ`continuity_summary`を返した場合は
進行不足として再生成します。

ビートファースト変換では、各サブセクションへ `structural_budget` を設定します。文字数に加えて、
ビート数、シーン数、会話／叙述比率、必要な状態変化数、主要判断数、残す未解決要素数を
本文生成契約として渡します。本文は `structure_metrics` で実現したシーン数・状態変化数・
主要判断数を報告し、完了イベント、状態差分、未解決要素、本文ブロックから算出した比率と
合わせて検証されます。会話／叙述比率には文字数比で ±0.15 の許容幅を設けています。

本文検証は責務別Validatorへ分割されています。

- `StateContinuityValidator`: 登場人物の現在地、参加範囲、発話可能状態
- `ProseQualityValidator`: 文字数、会話ブロック数、会話と叙述の存在
- `StructuralBudgetValidator`: ビート、シーン、状態変化、判断、未解決要素、文章比率
- `EventRealizationValidator`: 計画イベントの完了、予定外イベント、内部IDの本文混入
- `StateChangeEvidenceValidator`: 状態差分の根拠イベント、実効イベント、対象フィールド

`ScenarioBodyQualityChecker` は互換性のある統合窓口としてこれらを順番に実行します。
因果ギャップとビート階層は `beat_first_validation`、計画状態差分の実現は
`beat_first_state_validation` が独立して担当します。生成直後、補修後、チェックポイント復元時、
レビュー後のすべてで同じ責務別Validator群を使用します。

各本文生成単位の `state_updates.state_change_evidence` は必須です。各記録は一意な
`state_change_id`、`affected_state_fields`、変化内容、`evidence_event_ids`、
`effective_event_id` を持ちます。根拠にはその生成単位で完了したイベントだけを指定でき、
実効イベントは根拠イベントの一つでなければなりません。所持品、判明事項、関係変化、
登場要素、未解決／解決済みスレッドに差分がある場合、対応する対象フィールドを根拠台帳で
カバーする必要があります。検証後の記録は累積状態v7の `state_change_history` に統合され、
同じIDを異なる内容で再利用した場合や、`occurred_events` にない根拠を持つ場合は失敗します。

累積状態v8は `story-causal-debts.json` と `scenario-outline-traceability` から
`causal_debt_queue` を初期化します。一つのビートが複数シーンへ展開された場合は、そのビートの
全実現イベント完了をもって発生元・顕在化・回収の各時点を通過したと判定します。
キューは完了イベントIDだけから決定的に次の状態へ進みます。

```text
scheduled → pending → manifested → resolved
```

- 発生元ビートの全イベント完了: `pending` として登録
- 最早顕在化ビートと全 `beat_completed` 条件の完了: `manifested`
- 予定回収ビートの全イベント完了: `resolved`
- 期限ビート完了時に未回収: 停止せず `deadline_passed_unresolved` を記録

ビートに対応する実行時イベントがない、イベントIDが重複する、実行済み状態が
`occurred_events` に存在しないイベントを参照する、といったID整合性違反だけをエラーにします。
`state_change_recorded` と `information_revealed` の条件は自然言語で推測せず、
`manual_manifestation_conditions` として保持します。未払いまたは期限超過だけを理由に
本文生成を停止することはありません。

設定値の詳しい考え方は `SCENARIO_GENERATION_KNOWHOW.md` を参照してください。

OpenAIプロバイダーはJSON Schemaに従った出力を要求します。返却内容は単一のJSONオブジェクトである必要があります。
Markdownコードフェンス、説明文、JSON後方の余分な文章、ルート配列、重複キーは形式エラーとして拒否されます。

## 実行方法

画像生成を含む全ステップを実行します。

モック設定で新規実行する例です。

```powershell
python run_pipeline.py --config examples/pipeline.config.json --input examples/input.json
```

OpenAIプロバイダーで実行する例です。

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --input examples/input.json `
  --run-id openai-scenario-001
```

OpenAI設定ではテキスト生成と画像生成の両方に `OPENAI_API_KEY` を使用します。画像生成だけを
再開する場合の詳細は `IMAGE_GENERATION.md` を参照してください。

## 既存実行の再開

```powershell
python run_pipeline.py --run-id run-20260718-101010
```

## 指定ステップからの再開

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --run-id openai-scenario-001 `
  --from-step step-04-generate-sections
```

## 強制再生成

```powershell
python run_pipeline.py `
  --config examples/pipeline.openai.config.json `
  --run-id openai-scenario-001 `
  --from-step step-04-generate-sections `
  --force
```

生成条件を変更するとプロンプトハッシュも変わり、ハッシュが一致しないチェックポイントは再生成されます。

## チェックポイントと状態引き継ぎ

検証済みの各セクションは、次のディレクトリへアトミックに保存されます。

```text
output/<run-id>/artifacts/sections/
```

再試行や再開時には、有効なチェックポイントを読み込み、最初の未生成または無効なセクションから再開します。
統合成果物 `step-04-generate-sections.json` は、全セクションが成功した後にだけ保存されます。
失敗した実行でも、成功済みのセクションチェックポイントは保持されます。

各チェックポイントの `state_after` には次の情報が保存され、次のセクションへ渡されます。

- キャラクターの現在地
- 所持品
- 既知情報
- 人間関係の変化
- 発生済みイベント
- 未解決のプロット
- 直前のセクション全文

再開時には状態もチェックポイントから復元します。保存された状態とセクション本文が一致しない場合、
そのチェックポイントは無効として再生成します。

## 再試行戦略

再試行は、短時間再試行、プロンプト修正再試行、最終フォールバックのフェーズに分かれます。

```json
{
  "retry_strategy": {
    "short_retries": 1,
    "prompt_revision_retries": 2,
    "fallback_enabled": true
  }
}
```

- 接続エラーやタイムアウトは `short_retry` へ進みます。
- JSON形式、スキーマ、整合性、品質のエラーは `prompt_revision` へ進みます。
- プロンプト修正再試行では、前回の具体的な失敗理由をモデルへ渡します。
- 本番のセクション生成では、固定文やプレースホルダーによる代替成果物を保存しません。

## 整合性・品質検証

成果物を保存する前に次を検証します。

- キャラクターID、名前、役割の一貫性
- 正規化後に曖昧になるキャラクター名
- 未定義の参加者や話者
- 重複したブロックID
- 章・節の順序、番号、タイトル
- 本文文字数
- ナレーションとセリフの件数
- 必須イベントの記述

品質検証に失敗したセクションは、次の形式で保存されます。

```text
output/<run-id>/artifacts/sections/chapter-NNN-section-NNN.rejected.json
```

拒否ファイルには、失敗理由、実測した文字数とブロック数、要求値、生成されたセクション全文が含まれます。

最終エラーには、具体的な理由、試行回数、最後の再試行フェーズ、状態ファイル、トレースログのパスが表示されます。

## 温度ポリシー

生成温度は通常低く設定し、明示的に許可した創作ステップだけ高い温度を利用します。

```json
{
  "temperature_policy": {
    "low_temperature": 0.2,
    "diversity_temperature": 0.7,
    "diversity_steps": [
      "step-02-generate-outline",
      "step-04-generate-sections"
    ]
  }
}
```

設定と異なる温度をステップが報告した場合、その結果は拒否されます。
トレースには `temperature` と `temperature_mode` が記録されます。

## プロンプトバージョン

プロンプトは `prompts/catalog.json` で管理します。再現性を保つため、設定ファイルでバージョンを固定できます。
成功した実行のトレースには、プロンプトバージョンとSHA-256ハッシュが記録されます。

```json
{
  "prompt_versions": {
    "step-01-generate-character-profiles": "v1",
    "step-02-generate-outline": "v1",
    "step-03-generate-character-images": "v2",
    "step-04-generate-sections": "v2"
  }
}
```

2つの完了済み実行を比較する場合は次を使用します。

```powershell
python compare_prompt_runs.py output/run-baseline output/run-candidate
```

比較結果には、試行回数、失敗数、実行時間、入出力トークン、成果物変更の差分が表示されます。

## 固定構造とビート先行の自動比較

同じ入力を固定構造とビート先行で生成し、構造・重複・因果関係・本文イベント完了状況・
シーン種別の偏り・文章量・再試行・トークン・実行時間を一括比較できます。

```powershell
python compare_pipeline_modes.py `
  --input examples/input.json `
  --fixed-config examples/pipeline.config.json `
  --beat-first-config examples/pipeline.beat-first.config.json `
  --comparison-id mock-structure-comparison
```

OpenAIプロバイダで比較する場合は、設定ファイルを
`examples/pipeline.openai.config.json` と
`examples/pipeline.beat-first.openai.config.json` に置き換えます。両runと比較結果は
それぞれ `output/<comparison-id>-fixed`、`output/<comparison-id>-beat-first`、
`output/comparisons/<comparison-id>/` に保存されます。

完了済みrunだけを再分析する場合:

```powershell
python compare_pipeline_modes.py `
  --fixed-run output/existing-fixed-run `
  --beat-first-run output/existing-beat-first-run `
  --comparison-id existing-runs-comparison
```

`quality_signals` は「少ないほど望ましい」診断指標ごとの優位を示します。作品全体の
優劣は自動決定せず、JSONとMarkdownの結果を判断材料として残します。

## 出力ファイル

成果物は `output/<run-id>/` 以下へ生成されます。

- `artifacts/*.json`: 各ステップの成果物
- `artifacts/sections/*.json`: セクションごとのチェックポイント
- `artifacts/images/**/*.json`: 画像ごとのチェックポイント
- `assets/characters/<character-id>/*`: キャラクター基本画像と表情差分
- `run-state.json`: ステップの実行状態
- `trace.jsonl`: 詳細な実行トレース
- `summary.json`: 完了したパイプラインの統合結果
