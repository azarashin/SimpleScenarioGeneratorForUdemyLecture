# 人物間心理力学成果物の契約設計

## 目的

`character-interaction-dynamics.json`は、会話量や会話ターン数を指定する成果物ではない。
人物が相手を必要としながら、本音、自己像、恐れ、誤認、情報差によってすぐには目的を
達成できない状態を計画する。会話は、その心理状態を場面化した結果として必要な場合に
だけ発生させる。

## パイプライン上の位置

```text
step-02f-finalize-story-design
    ↓
step-02f1-plan-character-interaction-dynamics
    ↓
step-02g-assemble-story-scenes
```

02f1は監査済みビート、プロット、因果債務、物語全体設計、人物プロフィールから、
シーン番号に依存しない人物間心理力学を生成する。02gはこの成果物を具体的なシーンへ
割り当て、各シーンの`interaction_guidance`を作る。

## 三層の契約

### `interactionDynamic`

ビートに紐づく人物間心理力学として次を保持する。

- 表向きの目的、私的な目的、無自覚な欲求
- 恐れ、守りたい自己像、関係上の必要
- 相手への解釈と誤認
- 言葉にできない内容と、その代替表現
- 決裂時の代替手段、代償、譲れない境界
- 情報、権限、資源、感情などの非対称
- 非対称な情報・権限・資源を利用可能になる最初のビート
- 時間、第三者、社会的立場などの圧力
- 心理・関係上の期待変化と観察可能な証拠
- 非言語で表現する選択肢
- シーン編成に必要な条件

具体的な発言、発言順、会話ターン数は保持しない。

### `interactionGuidance`

02gが各シーンへ設定する場面化契約である。`interaction_mode`は次のいずれかとする。

- `negotiation`: 異なる結果を望む人物が相互依存の中で相手を動かそうとする
- `emotional_exchange`: 感情や関係認識の変化が中心となる
- `practical_exchange`: 作業上必要な情報・判断の交換が中心となる
- `nonverbal`: 行動、沈黙、距離、物の受け渡しなどで変化を示す
- `none`: このシーンでは人物間心理力学を扱わない

会話を使う三モードでは`conversation_onset`を必須とする。`nonverbal`では
`observable_nonverbal_behavior`を必須とし、`none`では心理力学参照や期待変化を
持たせない。

### `psychologicalFocus`

02kが各Subsectionへ転記する本文生成用の局所契約である。対象ビートで有効な人物、
自己像、誤認、未開示内容、期待変化だけを渡す。

`expression_channel`は`dialogue`、`mixed`、`nonverbal`、`internal`、`none`の
いずれかとする。この値は表現手段を示すだけであり、会話の量を要求しない。

## 会話導入の契約

`conversationOnset`は「なぜ今、この人物が、この話題を口にするのか」を保持する。

- 会話前に行われている活動
- 共有されている直近状況
- 会話を開始する人物
- 現在の観察、直前の行動、持ち越された問い、継続中の会話、緊急事態のいずれか
- 今話す理由と、話すことを妨げる心理的理由
- 最初の発言で達成しようとすること
- 表面上の話題、本当の争点、両者を接続する橋
- 直接本題へ入る場合の緊急性または既存文脈

長い前置きは要求しない。契機が明確なら一つの観察や行動から直接始めてよい。
挨拶、雑談、ためらいを導入のためだけに追加してはならない。

## 開示境界

`exposureBoundary`は内容を次の三種へ分ける。

- `may_be_spoken_directly`: この場面で明示してよい
- `may_be_implied_only`: 行動、言いよどみ、回避、言外の反応に留める
- `must_remain_unspoken`: 後続の開示計画を守るため明示してはならない

本人が自覚し直接説明できる心理と、読者が行動から推測する心理を区別する。

## 停止条件

次はHard errorとする。

- Schema不正
- 存在しない人物、ビート、関係アークの参照
- 参加人物と人物別心理状態の不一致
- 対象ビートへ参加していない人物の割り当て
- 人物がまだ知らない情報の使用
- 02gで存在しない心理力学IDを参照
- 会話モードなのに発話契機がない
- `nonverbal`なのに観察可能な行動がない
- `none`なのに心理力学参照または期待変化がある
- `must_remain_unspoken`を共有済み状態として登録

## 非Blocking評価

次はRepairableまたはAdvisoryとし、意味評価だけを理由に停止しない。

- 発話契機が弱く感じられる
- 表面話題から本当の争点への移行が硬い
- 心理描写が浅い
- 警戒している人物が本音を早く開示する
- サブテキストが弱い
- 会話より非言語行動の方が自然に見える
- 導入が挨拶や雑談で冗長になっている

局所修復が失敗した場合は、構造検証済みの元成果物を維持して警告を記録する。

## 意味Validatorで補う制約

JSON Schemaだけでは配列間のID一致や物語上の時系列を検証できないため、実装時に
意味Validatorで次を確認する。

- `plot_id`が`story_plot.plot_id`と一致する
- すべての心理力学IDが一意である
- `source_beat_ids`が実在する
- 心理状態の人物集合が参加人物集合と一致する
- 解釈・誤認の対象人物が同じ心理力学の参加者である
- 圧力対象、非対称情報の保持者・既知人物が参加者である
- 関係アークの人物集合と参加人物集合が矛盾しない
- 開示内容がビート時点の既知情報と情報開示計画に反しない
- 非対称要素の`available_from_beat_id`が利用元ビートより後にならない
- シーンの心理力学参照が、そのシーンで実現するビートに対応する
- Subsectionの`psychologicalFocus`が親シーンの心理力学を逸脱しない

## 採用しない制約

- 最低・最大会話ターン数
- 必須の要求・拒否・反論回数
- 必須の話題移行段階数
- 心理描写の最低文数
- すべての対人シーンでの交渉強制

これらは冗長な応酬や不自然な進行を招くため、成果物、プロンプト、Validatorの
いずれにも品質条件として導入しない。

## 実装済みのシーン接続

- `step-02g-assemble-story-scenes`は`character_interaction_dynamics`を必須入力とし、
  各シーンへ必ず1つの`interaction_guidance`を設定する。
- `step-02h-review-story-scenes`も同じ人物間力学成果物を受け取り、修正後のシーンを
  採用する前に人物間力学との整合性を監査する。
- `pipeline/scene_interaction_validation.py`は、成果物間のID、参加人物、ビート、
  情報利用時期、開示境界、割り当て、期待変化の整合性を検証する。
- 主観的な品質問題は停止条件にせず、レビュー警告として扱う。会話ターン数は
  引き続き強制しない。

## 実装済みの本文生成接続

- `step-02k-convert-to-scenario-outline`は人物間力学成果物を受け取り、該当ビートの
  Subsectionへ`psychological_focus`を転記する。
- `psychological_focus`には、対象人物、表面上と内在する対立、守ろうとする自己像、
  誤読、未開示内容、会話導入、表現経路、期待変化を局所化する。
- 人物間力学の対象外となるSubsectionは、`expression_channel=none`の空契約とする。
- `pipeline/outline_interaction_validation.py`は、親シーンとの人物・力学ID・会話導入・
  未開示内容・期待変化の整合性を検証する。
- 本文生成は`psychological_focus`から必要な会話・非言語行動・内面描写を選ぶ。
  dialogue block数や固定された会話進行段階は品質条件として強制しない。

## 実装済みの本文検証とレビュー

- `pipeline/body_interaction_validation.py`は、生成・レビュー済み本文を
  Subsection単位の`psychological_focus`と照合する。
- `expression_channel=nonverbal`のSubsectionに台詞がある場合と、
  `unspoken_material`の文言が台詞として直接出現した場合はHard errorとする。
- dialogueまたはmixed指定で対象人物の発話がない場合は、表現経路を再検討するための
  非停止警告とする。台詞を機械的に追加する修復は要求しない。
- 会話導入の弱さ、話題移行の唐突さ、心理表現の浅さ、誤読・自己像の表現不足は
  Step 04レビューのwarning対象とし、それだけを理由に`passed=false`にしない。
- Step 04の生成・補修・レビューのいずれも、dialogue block数や固定された応酬順序を
  品質条件として使用しない。

## 実装済みの最終推敲保護

- `step-04c-final-polish`は`scenario_outline`を入力とし、対象セクションの
  `psychological_focus`を推敲プロンプトへ渡す。
- 推敲は表現経路、会話導入、自己像、誤読、未開示内容、期待変化を維持し、
  サブテキストを説明へ置き換えない。
- 推敲直後に本文人物間力学Validatorを実行し、Hard errorは
  `FinalPolishResponseError`としてprompt revisionへ戻す。
- `step-04d-validate-final-polish-state`でも全セクションを再検証するため、
  キャッシュから復元された最終本文も検証を迂回できない。
- 非停止警告は`final-polish-state-validation.json`の
  `interaction_warnings`へ記録する。

## 参照シナリオの表現モード

`examples/beat-first`は次の人物間力学をE2E例として保持する。

- `practical_exchange`: 融資拒否後、机上の資料から担保条件へ入る実務交換
- `negotiation`: 共同創業者が相互依存と権限差の中で担保判断を争う交渉
- `nonverbal`: 失敗した会場と損失表の扱いだけで責任受容を示す非言語場面
- `emotional_exchange`: 共同承認規則の修正を通じて信頼回復を試す感情交換

実務交換が複数ビートにまたがる場合、会話導入は最初のSubsectionにだけ、
期待変化は最後のSubsectionにだけ転記する。非言語Subsectionの構造予算は
`dialogue_ratio=0`、`narration_ratio=1`とし、本文生成から最終推敲まで
台詞を追加しない。
