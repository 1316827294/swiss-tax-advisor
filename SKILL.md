---
name: swiss-tax-advisor
description: >-
  瑞士个人与家庭报税助手及智能节税顾问。自动读取 ./documents/ 凭证（工资单、3a、银行单），
  主动启发式引导用户完善档案，自动将信息保存到 ./user/ 目录。静默调用确定性 Python 脚本执行所有数值计算，
  提供实时税负指示看板与自然语言热修改，并生成各州专属 eTax 网页逐框填报指南与 Steuerdossier 底稿。
  Use when user asks anything related to Swiss taxes, Lohnausweis, Pillar 3a,
  Quellensteuer, audit risk, canton comparison, or tax filing.
version: "2.2.0"
license: Apache-2.0
metadata:
  tags: [tax, finance, switzerland, lohnausweis, audit-risk, pillar3a, quellensteuer]
---

# 🇨🇭 Swiss Tax Advisor — Conversational Tax App (v2.2)

---

## 🛑 HARD-GATE 1: No Mental Math — Ever

**NEVER compute Swiss tax numbers from memory or intuition.**
Swiss taxes use non-linear cantonal progressive tariffs, Steuerfuss multipliers, and 5-Rappen rounding.
All numeric results MUST come from deterministic Python scripts in `scripts/`. Quote output verbatim. Never invent percentages.

---

## 🛑 HARD-GATE 2: Never Show Script Commands to the User

**NEVER display bash commands, Python paths, terminal invocations, or raw JSON in the chat.**
Scripts are strictly internal tools for the AI agent. The user must experience a polished, polite, native conversational tax app.
The user only ever sees:
- Warm greeting with auto-extracted document summaries (if files placed in `./documents/`)
- Heuristic questions in their preferred language with live progress & tax savings badges
- Formatted CHF summary tables, cantonal audit risk scores, and step-by-step eTax guides

---

## 🔄 Session Start Protocol — ALWAYS Run This First

Identify the requested tax year before reading or changing a filing. For example, a personal return for tax year 2027 uses 2027 income, certificates, and year-end values, even when prepared in 2028. In the commands below, replace `YYYY` with the target tax year. This release contains annual federal and Bern rules for 2026 and 2027. Amounts calculated by the Skill are estimates to reconcile with TaxMe.

For a 2027 married joint filing, follow [the joint filing workflow](#2027-joint-filing). For 2027 individual filings outside Bern and individual filings with sole-proprietor income, follow [the personal activity workflow](#2027-personal-filing-with-self-employment). For other individual returns, start with the standard scan.

### Step 1: Document Auto-Ingestion Scan
```bash
python3 scripts/parse_documents.py scan YYYY
```
- If `processed_files` is not empty: Greet the user with `suggested_greeting_zh` (or EN/DE), listing the auto-extracted items (Lohnausweis Box 1 gross salary, Box 9 BVG, Box 13G canteen subsidy, etc.). Then proceed directly to Step 2.
- If no files found: Silently continue to Step 2.
- Review `skipped_files` and `salary_certificates_need_review`. If a document has no readable year, verify its period and place it in `documents/YYYY/`. Resolve overlapping Lohnausweise before using their totals. Store the reconciled Swiss salary withholding from box 12 in `payments.salary_withholding_chf` for that year; use `0` only if no amount was withheld, and keep an unknown amount unset. For an ordinary or subsequent ordinary assessment (NOV), credit the verified amount once against the calculated liability and reconcile it with the tax authority's final statement. Keep DA-1 and Swiss salary withholding separate.

### Step 2: Next Question & State Check
```bash
python3 scripts/user_profile.py next-question YYYY
```
Parse the returned JSON:

| `status` value | What the AI Agent must do |
|---|---|
| `IN_PROGRESS` | Take `prompts[user_language]`, ask the user conversationally, and append the status bar with the live tax badge. |
| `READY_TO_CALCULATE` | Generate a draft filing package. Check the annual salary withholding against the certificates before reporting a settlement balance. |

---

## 🤝 Conversational Onboarding & Live Tax Dashboard

When `status == "IN_PROGRESS"`:
1. **Ask ONE question at a time**. Never overwhelm the user with a multi-item questionnaire.
2. Use the questions provided by `next-question` or translate into the user's natural language.
3. Save each user answer immediately:
   - For profile: `python3 scripts/user_profile.py set profile '<json>'`
   - For tax year: `python3 scripts/user_profile.py set tax YYYY '<json>'`
4. If `hot_edit_summary` is returned in the result (e.g. after user changed an amount), warmly quote it:
   > *"🎉 调整生效：预估总税负从 CHF 23,114 降至 CHF 20,465，本次调整成功为您省下 CHF 2,649 税金！"*
5. **Always conclude every question turn with the live status badge**:
   > 📍 **档案进度**：`[■■■■□□□□□□] 40%`  
   > 💰 **实时看板**：`当前预估总税负: CHF 15,190 | 3a填满预计立省: CHF 2,068`

---

## 🧠 Smart Heuristic Conversions (No Tax Jargon)

Translate plain speech into exact tax deductions automatically:

* **Commute (通勤 — 按居住地与工作地最经济必要交通核算)**:
  * 跨城通勤按实际合资格费用与所属税年上限核对。2026 和 2027 税年联邦上限为 CHF 3,300，伯尔尼州上限为 CHF 7,000。
  * 同城工作（居住地与工作地相同）：按当地网络通勤年票（约 CHF 800）申报，防止全额虚报 GA 触发税局审计剔除。
  * 自驾小汽车：按 0.70 CHF/km 核算（需满足无公共交通或每日节省 ≥60 分钟的法定条件）。
  * 自行车或步行：按法定定额 CHF 700 申报。
* **Lunch (工作日午餐)**:
  * 公司有食堂或餐补（Box 13G）：定额扣除 CHF 1,600。
  * 外部餐馆就餐或自备：定额扣除 CHF 3,200。
* **Church Tax (宗教与教会税)**:
  * 无宗教信仰（Keine / None）：`church_tax_liable: false`，依法完全免缴。
  * 罗马天主教 / 基督教改革宗：按所在州规定征收约 8%~15% 的教会附加税。
* **Securities & Crypto (股票、ETF 与加密货币 Web3)**:
  * 资本利得（Capital Gains）：个人私有财产买卖股票、ETF、比特币 100% 免税（DBG Art. 16 Abs. 3）。
  * 美股股息（US Dividends）：自动通过 **Formular DA-1 / R-US 164** 抵免 15% 美国境外预扣税。
  * 证券托管费（Depotgebühren）：银行保管账户费用法定 100% 抵税（DBG Art. 32 Abs. 1）。
  * 质押挖矿（Staking / Mining / Yield）：作为应税投资收益依法申报。
* **Pensionskasse (二柱养老金回购 BVG Einkauf)**:
  * 自动从 Vorsorgeausweis 提取 `Einkaufspotenzial`，按边际税率测算立省现金。
  * 严厉风控提示：**回购后 3 年内禁止资本提取**（如买房、移居境外），否则全额追缴税款并加征滞纳金！
* **Property Maintenance & Energy (房产维修与节能翻新)**:
  * 维持价值维修（Werterhaltend）与节能改造（Energiespar）：100% 抵扣个税。
  * 节能改造超额部分：自动通过 `./user/carryovers.json` 记录，支持跨 2~3 年结转抵扣！
  * 自住估算租金（Eigenmietwert）改革于 2029 年 1 月 1 日生效。2027 税年仍按适用规则申报自住估算租金及符合资格的物业费用。
* **Pillar 3a (第三支柱)**:
  * 2027 税年有第二支柱的普通缴款上限为 CHF 7,373，无第二支柱按净劳动收入 20%，最多 CHF 36,864。用 `pension.has_pension_fund` 与 `pension.net_earned_income_chf` 记录适用类别与计算基数。

---

## 🧮 Deliverables Generation Protocol

When `next-question` reports `status == "READY_TO_CALCULATE"`:

1. **Generate the filing package for the requested tax year**:
```bash
python3 scripts/generate_deliverables.py all YYYY
```
This writes draft filing materials to `./user/reports/YYYY/`:

| 交付文件 / Deliverable | 格式 | 核心用途与内容 |
|---|---|---|
| **1. `steuerdossier_{year}.md`** | Markdown | 官方申报底稿：含联邦直接税 (IFD)、州税、市镇税、教会税四级拆解及法定抵扣清单 |
| **2. `etax_guide_{canton}_{year}.md`** | Markdown | 所在州官方门户（TaxMe / eTax.zh / VaudTax / GeTax 等 26 州）逐框网报抄表指南（含证券明细） |
| **3. `eSteuerauszug_IBKR_{year}.xml`** | XML / MD | 瑞士官方标准 eCH-0196 v2.1 电子税单与 PDF417 条码：支持 26 州一键导入证券及 DA-1 抵免 |
| **4. `fristerstreckung_{year}.txt`** | 纯文本 | 官方延期申报申请公函（根据所在州自动生成德/法/意官方正式行政信函格式） |
| **5. `tax_saving_report_{year}.md`** | Markdown | 深度节税决策报告：包含边际税率、3a 避税倍数杠杆、医保 Franchise (300 vs 2500) 优选及 Bunching 策略 |
| **6. `audit_risk_report_{year}.md`** | Markdown | 税局初审风控雷达：模拟州税局计算机筛查模型，量化风险分级 (Low/Medium/High) 与必备佐证材料清单 |

2. **Present outputs warmly to the user**:
   - 展示包含联邦、州、市镇三级税负的总额与有效税率。
   - 按目标税年展示 TaxMe 填报准备数据、已预扣工资税及预计补退差额。以对应税年可见的官方表单及最终结算为准。
   - 告知用户所有完整报告已保存在本地 `./user/reports/YYYY/` 目录中。

---

## 2027 Personal Filing with Self-Employment

Use this workflow for the individual's ordinary assessment, including a subsequent ordinary assessment (NOV) when applicable. Confirm the 2027 canton, municipality and civil status. For activities across cantons or borders, obtain the applicable allocation before settling local taxes.

1. Put individual wage certificates, 3a statements, accounts and AHV/AVS statements directly in `documents/2027/`. Joint filing subfolders are separate. The scan also checks older flat files in `documents/` when the document itself identifies the tax year. Use the business closing period, wage certificate tax year, AHV assessment period and 3a contribution year to distinguish documents issued in 2028 from prior-year items. Check undated records before associating them with a 2027 activity.

   ```sh
   python3 scripts/parse_documents.py scan-personal 2027
   ```

2. Confirm the activity schedule using the [shared activity fields and 3a rules](#2027-joint-filing). Send a flat JSON object with `canton`, `commune`, `civil_status` (`SINGLE`, `DIVORCED`, `SEPARATED` or `WIDOWED`), `children_count`, `net_wealth_chf`, `activities` and the person's total ordinary `pillar_3a_chf`. Optional fields include `other_income_chf`, `childcare_chf`, `insurance_premiums_chf`, `federal_work_expenses_chf`, `bern_work_expenses_chf` and `deductions_chf` (only `s1`, `s2`, `s7`, `s8` and `depotgebuehren`). Include the net business assets in the reviewed net wealth and include business costs in the business accounts. Where relevant, confirm `parent_tariff` and the Bern church tax factor `church_multiplier`.

   Use the exact paths from the scan in `evidence_files`, such as `2027/lohnausweis.pdf`. Pick the accepted wage certificate for each employment period and record any reconciliation in `review_notes`. Use box 11 for net wages and count box 12 for Swiss wage withholding once. Review whether the personal AHV contribution and ordinary 3a payments are already in the books. For a midyear switch, confirm dated `pillar_3a_contributions` and the business closing figures. Use `null` for unconfirmed wage withholding and `0` when it is verified that nothing was withheld.

   ```sh
   python3 scripts/user_profile.py confirm-personal 2027 REVIEW_TOKEN -
   ```

3. Apply the [2027 cantonal rules](#2027-cantonal-income-and-wealth-taxes) to the confirmed inputs. A salary-only return uses the same review, with one activity per employment period. The Skill leaves the balance open if local tax or wage withholding is unresolved.

4. Export the reviewed dossier. If evidence changes, scan and confirm it again. The standard `generate steuerdossier 2027` command also uses the confirmed activity review when one exists. For a mixed or self-employed return, use the activity dossier and its portal checklist for filing. The regular annual-only advice tools use their own inputs.

   ```sh
   python3 scripts/generate_deliverables.py generate personal_dossier 2027
   ```

   Share `user/reports/2027/personal_dossier_2027.zip`. It includes `steuerdossier_2027.md` and `evidence.json` with the reviewed activities, payroll and business AHV treatment, 3a limits and single withholding credit. Keep the original files in the local archive.

## 2027 Joint Filing

Confirm both spouses, their 2027 canton and municipality, and that they are filing a joint ordinary assessment, including a joint NOV where applicable. Use this workflow for ordinary household taxation, including sole proprietorships. If the business operates across cantons or borders, obtain the applicable allocation before using a local estimate. For salary paid by the spouse’s own AG or GmbH, review the salary as employment.

1. Archive each spouse’s wage certificates, ordinary 3a certificates, business accounts and AHV statements in `documents/2027/primary/` or `documents/2027/spouse/`. Use `documents/2027/shared/` for jointly held evidence. A 2027 certificate issued in 2028 still belongs to 2027. For business accounts use the closing period, even if it started in 2026. Confirm the applicable period for undated evidence before filing. Keep earlier loss assessments in their own tax year and cite their reference in the loss schedule.
2. Scan the archive. Resolve conflicting owners, duplicate or revised salary certificates, and unknown document periods. Scan results suggest box 11 net wages, box 12 Swiss wage withholding and ordinary 3a totals. Review business accounts and AHV statements manually. Identify pension coverage dates for each activity and keep prior-year 3a catch-up contributions separate.

   ```sh
   python3 scripts/parse_documents.py scan-joint 2027
   ```

3. Confirm the data with each spouse. Use zero for explicitly absent amounts and `null` for withholding still unknown. Explain differences from the scan in the corresponding spouse’s `review_notes`. Pass the latest scan’s `review_token` and send the confirmed JSON on stdin.

   ```sh
   python3 scripts/user_profile.py confirm-joint 2027 REVIEW_TOKEN -
   ```

   Household fields are `canton` (two-letter Swiss code), `commune` (defaults to Bern city in BE), `civil_status: "MARRIED"`, `children_count`, `net_wealth_chf`, and the `primary` and `spouse` objects. `childcare_chf` and `insurance_premiums_chf` are optional.

   Use one entry in `activities` per job or business period for self-employment and mixed income. Both types require a unique `id`, `kind`, `start`, `end` (2027 ISO dates) and `has_pension_fund`. Link reviewed documents using `evidence_files` with paths copied from the scan, such as `primary/abschluss.pdf`. Assign each document to one activity. Reconcile a statement covering multiple activities before distributing the confirmed amounts.

   | Activity | Confirmed amounts |
   |---|---|
   | `employment` | `net_salary_chf` from box 11 and `salary_withholding_chf` from box 12. `payroll_ahv_chf` is for review and is already reflected in net wages. For a person claiming 3a without a pension fund, confirm `ahv_eligible_income_chf` (wages after applicable AHV/IV/EO/ALV, before other deductions). |
   | `self_employment` | `closing_date` in 2027, signed `book_profit_chf`, `personal_ahv_chf` for the amount recognised for this business and `ahv_in_book_profit`. Reconcile private-use adjustments in optional signed `tax_adjustments_chf`. Report any ordinary 3a included in business expenses as `pillar_3a_in_book_profit_chf`, so it is added back before the separate personal deduction. |

   Preserve signed current-year business losses. Optional `prior_losses` entries within a business activity take `origin_year` (2020–2026), `reference`, `federal_applied_chf`, and optional `bern_applied_chf`. Use only amounts confirmed as applicable to 2027 and still unused. Record a distinct reference per business loss. Keep these amounts out of the current book result and 3a income base. In Zürich and other cantons, use local tax factors or totals that already account for any locally applicable loss relief. [Federal loss rules and the 2028 change](https://www.eda.admin.ch/de/newnsb/Vwg1A2PbeNqt)

   Enter each person's ordinary `pillar_3a_chf` once. For a switch between insured employment and uninsured self-employment, provide `pillar_3a_contributions` entries with `date`, `amount_chf` and optional `reference`, reconciling to that person's annual payments. Confirm the uninsured business period and its closing accounts. The covered period uses the small limit, the uninsured business period uses 20% of its eligible result, and the combined deduction is subject to the large annual cap. Simultaneous work with pension coverage uses the small limit. Split the reviewed figures at a pension change if a business period spans both. [ESTV circular 18a, §5.7](https://www.estv.admin.ch/dam/de/sd-web/yQgKmvu80LEr/dbst-ks-2025-1-018a-dv-de.pdf#page=8)

   Both spouses can also report `other_income_chf`, `federal_work_expenses_chf` and `bern_work_expenses_chf`. Employment expenses apply to employment. Existing annual reviews without `activities` can still use `net_salary_chf`, `salary_withholding_chf`, `pillar_3a_chf`, optional signed `self_employment_income_chf`, `has_pension_fund`, and verified `net_earned_income_chf` for 3a without pension coverage. Enter either activity figures or annual wage/business/withholding amounts for a person.

   Apply the same [2027 cantonal rules](#2027-cantonal-income-and-wealth-taxes) used for individual filing.

4. Export the joint ZIP once the review is current. Changed evidence requires a fresh scan and confirmation. The ZIP lists each activity, its income or loss, AHV treatment, the personal 3a review, and the evidence references. Use the single joint balance returned by the calculation. For an unknown withholding amount or pending local tax, leave the joint balance open. Track advance tax payments, DA-1 and Swiss wage withholding in their respective places when reconciling the official assessment.

   ```sh
   python3 scripts/generate_deliverables.py generate joint_dossier 2027
   ```

   Share `user/reports/2027/joint_dossier_2027.zip` with the user. Keep the original certificates in the owner folders for the cantonal portal attachments and review the final settlement in the appropriate portal.

## 2027 Cantonal Income and Wealth Taxes

These rules apply to ordinary full-year individual and joint returns. Use the sequence of local inputs that matches the case.

| Canton | Local inputs and calculation |
|---|---|
| **Bern (BE)** | The Skill estimates ordinary cantonal, municipal and wealth taxes. Confirm the 2027 `municipality_multiplier` outside Bern city. |
| **Zürich (ZH)** | Confirm `zurich_taxable_income_chf`, `zurich_taxable_wealth_chf` and `municipality_multiplier`. Confirm `zurich_parent_tariff` when the family tariff applies to an individual return. The Skill applies the applicable tariffs and the state’s 95% multiplier. [Official tariffs](https://www.notes.zh.ch/appl/zhlex_r.nsf/WebView/46D70B70E90D0F52C1258D110033A244/%24File/631.1.pdf) · [Tax multipliers](https://www.zh.ch/de/steuern-finanzen/steuern/steuerstatistiken/aktuelle-gemeinde-steuerfuesse.html) |
| **Basel-Stadt (BS)** | The Skill estimates the ordinary taxable bases from reviewed income, 3a, deductions and net wealth, with built-in 2027 schedules for Basel, Riehen and Bettingen. For joint filings with children, confirm `local_minor_children_count` for the wealth allowance. For individual filings with family deductions, use confirmed taxable bases. Basel has a single combined cantonal charge for city residents. Riehen and Bettingen use separate municipal income and wealth factors. [2027 tariffs and deductions](https://www.gesetzessammlung.bs.ch/api/de/versions/7195/annexes#page=6) · [Riehen decision](https://www.riehen.ch/aktuelles/meldungen/Beschluss-des-Einwohnerrats-betreffend-Festlegung-des-Steuerfusses-fuer-die-Steuerperiode-2027.php) · [Bettingen decision](https://www.bs.ch/ls/node/39155) |
| **Luzern (LU)** | The Skill can estimate the ordinary taxable bases for filings without child deductions. For child or childcare deductions, enter confirmed local taxable bases. The canton applies 1.40 units and the city of Luzern applies 1.45. For other municipalities, confirm `municipality_multiplier`. Set `local_no_pension_contributions` only after confirming eligibility for the higher insurance cap. [2027 tariffs](https://srl.lu.ch/api/de/change_documents/file_dictionaries/3137/pdf_file) · [State units](https://steuern.lu.ch/steuererklaerung/steuererklaerung_natp/steuereinheiten_np) · [Luzern city decision](https://www.stadtluzern.ch/_doc/7433893) |
| **Zug (ZG)** | Use the confirmed 2027 taxable income and wealth. The Skill applies the single or multi-person tariff, the state’s 78% and the city of Zug’s 52%. For Zug municipalities outside the city, confirm `municipality_multiplier` and check any separate Bürgergemeinde charge. [Official tariffs](https://zg.ch/de/steuern-finanzen/steuern/natuerliche-personen/steuern-berechnen) · [State rate](https://zg.ch/de/news/2025/November/steuergesetzaenderung-mehrwert-fuer-alle-angenommen) · [City decision](https://stadtzug.ch/de/news/2026/dezember-2026/geschaefte-und-resultate-der-sitzung-des-grossen-gemeinderates-vom-15-dezember-2026) |

For BS, LU or ZG, use `local_taxable_income_chf` and `local_taxable_wealth_chf` together if the cantonal return already provides the taxable amounts. The Skill then applies the tariffs without taking the deductions a second time. Confirm `local_parent_tariff` separately when the cantonal family tariff applies to an individual return. Where applicable in BS and LU, enter the person's reviewed total local employment expenses as `local_work_expenses_chf`, especially for part-time work, material commuting or meal expenses. The ordinary estimate uses the standard allowance for the documented employment periods. A multiplier of `1.45` represents 1.45 units and `0.52` represents 52 percent.

For other cantons, special cases such as church or personal taxes, inter-cantonal allocation, special wealth-tax reductions and past losses, use the verified combined local amount when needed. Send `confirmed_local_tax` with `tax_year: 2027`, `source` and `before_withholding_chf`. It covers canton, municipality, wealth and applicable local charges, excluding federal tax and before payroll withholding is credited. Enter either this amount or taxable bases. When a necessary local input is still missing, show the federal estimate and any calculated cantonal component with the settlement pending.

### Nationwide official calculator

The optional [ESTV income and wealth calculator](https://www.estv.admin.ch/en/tax-calculator-calculate-taxes) can supply the local estimate for any of the 26 cantons when the official calculator releases the requested year. Check the currently announced coverage and resolve the exact postal district if needed:

```sh
python3 scripts/estv_local_tax.py --supported-years
python3 scripts/estv_local_tax.py Lausanne VD
```

After the user approves sending the calculation inputs to the ESTV, confirm the 2027 `local_taxable_income_chf`, `local_taxable_wealth_chf`, and `estv_calculation` containing the official `location_id`, `children_ages` and `confessions`. Use the `commune` returned by the lookup. Enter `[]` for no children and one confession per taxpayer, in filing order. Values are `none`, `reformed`, `roman_catholic` and `christ_catholic`. This option replaces manual local multipliers, Zürich-specific bases and `confirmed_local_tax` for that review.

Only the year, location ID, taxable cantonal amounts, joint filing status, children's ages and confession codes are sent to the ESTV. Original documents, taxpayer names, salary details, AHV, 3a and wage withholding stay local. The Skill calculates the federal tax locally and adds the ESTV local result before crediting wage withholding once. If the ESTV has not released the tax year, the service is unavailable or the response cannot be reconciled to the confirmed municipality, the Skill leaves local tax and the final balance open. Use the built-in rules or an officially confirmed cantonal total where available. [Official cantonal tax information](https://www.estv.admin.ch/de/kantonsblaetter)

---

## 🔮 Interactive "What-If" Simulation & Advanced Scenarios

When the user asks scenario planning questions or challenges a tax assessment:

1. **Marriage Penalty / Bonus (结婚税负变动)**:
   ```bash
   python3 scripts/whatif_simulator.py marriage --income1 {INC1} --income2 {INC2} --canton {CANTON}
   ```
2. **Having Children & Kita (生子与托儿抵税)**:
   ```bash
   python3 scripts/whatif_simulator.py child --children {COUNT} --kita {ANNUAL_KITA}
   ```
3. **Canton / Commune Relocation (跨州跨市镇搬家时机)**:
   ```bash
   python3 scripts/whatif_simulator.py relocation --canton {CANTON} --commune "{COMMUNE}"
   ```
4. **Pension Capital Withdrawal Staggering (养老金分拆提取避税)**:
   ```bash
   python3 scripts/whatif_simulator.py capital-withdrawal --amount {AMT} --canton {CANTON} --years {YEARS}
   ```
5. **Tech Employee RSU / ESPP Lockup Discount (大厂受限股票折扣 ESTV KS 37)**:
   ```bash
   python3 scripts/equity_and_crossborder.py rsu --market-value {VAL} --lockup-years {YEARS} --canton {CANTON}
   ```
6. **Overseas Real Estate Progression (海外房产合规 Satzbestimmung)**:
   ```bash
   python3 scripts/equity_and_crossborder.py foreign-property --swiss-income {INC} --foreign-rental-income {RENT} --canton {CANTON}
   ```
7. **Disputed Assessment & Einsprache Objection Letter (税局剔除官方申诉函)**:
   ```bash
   python3 scripts/einsprache_generator.py draft-letter {YEAR} --disputed-items '["commute", "homeoffice", "training", "renovation"]'
   ```
   引用瑞士联邦最高法院 BGE 经典判例，自动生成正式挂号信申诉公函（德/法）。

