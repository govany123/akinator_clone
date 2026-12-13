# Knowledge Base Optimization Plan (Proposed Only — Zero Auto-Edits)

> **Safety Guarantee:** Generated in strict read-only mode (`?mode=ro` + `PRAGMA query_only = ON`). No entities were merged, no weights modified, and no production or local databases were altered. Every item below requires explicit human review before promotion.

## 1. Executive Summary

| Metric | Value |
|---|---:|
| Integrity / FK Violations | `ok` / `0` |
| Entities (`real_person` / total) | `112` / `304` |
| Questions | `420` |
| Weight Rows (`known` / `unknown` / missing) | `17653` / `109633` / `394` |
| Avg Known Answers (All / Real Persons) | `58.07` / `55.42` |
| Proposed Duplicate Entity Merges | `14` |
| Proposed Duplicate/Near-Dup Question Merges | `60` |
| Poor-Coverage Questions (`0-known` / `1-known` / `zero-var`) | `37` / `289` / `20` |
| Hard-to-Distinguish Entity Pairs (`real` / total) | `623` / `647` |
| Confusion Clusters (`0` strong diffs across `>=20` Qs) | `17` |
| Suggested Non-Discrete Weight Normalizations | `39` |

## 2. Duplicate Entities (Suggested Merge Candidates)

Merging duplicate entries prevents probability splitting (e.g., identical characters tying near `0.50` each).

| Priority | Keep (Richer) | Merge Candidate | Real? | Sim | Known (Keep/Merge/Shared/Transfer) | Reason |
|---|---|---|---|---:|---|---|
| P0 | `199`: كاظم الساهر (Kadim Al Saher) | `280`: كاظم الساهر (Kadim Al Sahir) | Yes | `1.0` | `72` / `64` / `64` / `+0` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `7`: إيرين ييغر | `306`: إيرين ييغر (Eren Yeager) | No | `1.0` | `55` / `15` / `12` / `+3` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `12`: لايت ياغامي (Light Yagami / Kira) | `270`: لايت ياغامي (Light Yagami) | No | `1.0` | `64` / `64` / `64` / `+0` | identical normalized Arabic name; shared English alias (light yagami); high name similarity (1.0) |
| P0 | `45`: تانجيرو كامادو (Tanjirou Kamado) | `294`: تانجيرو كامادو (Tanjiro Kamado) | No | `1.0` | `64` / `59` / `59` / `+0` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `54`: كاتسوكي باكوغو (Katsuki Bakugou) | `307`: كاتسوكي باكوغو (Katsuki Bakugo) | No | `1.0` | `63` / `16` / `15` / `+1` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `203`: وولفرين (Wolverine / Logan) | `298`: وولفرين (Wolverine) | No | `1.0` | `72` / `59` / `58` / `+1` | identical normalized Arabic name; shared English alias (wolverine); high name similarity (1.0) |
| P0 | `274`: سانجي (Sanji) | `173`: سانجي (Vinsmoke Sanji) | No | `1.0` | `67` / `59` / `59` / `+0` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `275`: شوتو تودوروكي (Shoto Todoroki) | `50`: شوتو تودوروكي (Shouto Todoroki) | No | `1.0` | `68` / `61` / `61` / `+0` | identical normalized Arabic name; high name similarity (1.0) |
| P0 | `297`: كابتن أمريكا (Captain America) | `177`: كابتن أمريكا (Captain America / Steve Rogers) | No | `1.0` | `59` / `59` / `58` / `+1` | identical normalized Arabic name; shared English alias (captain america); high name similarity (1.0) |
| P0 | `260`: روي موستانغ (Roy Mustang) | `113`: روي موستانج (Roy Mustang) | No | `0.957` | `71` / `56` / `56` / `+0` | shared English alias (roy mustang); high name similarity (0.957) |
| P0 | `121`: ديرديفيل (Daredevil) | `309`: دارديفيل (Daredevil) | No | `0.944` | `56` / `19` / `17` / `+2` | shared English alias (daredevil); high name similarity (0.944) |
| P0 | `264`: ديدبول / ويد ويلسون (Deadpool / Wade Wilson) | `213`: ديدبول (Deadpool / Wade Wilson) | No | `0.831` | `64` / `58` / `58` / `+0` | shared English alias (deadpool, wade wilson) |
| P0 | `279`: دكتور سترينج / ستيفن سترينج (Doctor Strange) | `138`: دكتور سترينج (Doctor Strange) | No | `0.806` | `69` / `56` / `56` / `+0` | shared English alias (doctor strange) |
| P0 | `233`: المرأة القطة (Catwoman / Selina Kyle) | `265`: كات وومن / سيلينا كايل (Catwoman / Selina Kyle) | No | `0.73` | `76` / `66` / `62` / `+4` | shared English alias (catwoman, selina kyle) |

## 3. Duplicate & Near-Duplicate Questions (Real-Person Relevant First)

| Priority | Keep Question | Retire/Merge Candidate | Real? | Sim | Known (Keep/Retire/+Transfer) | Reason |
|---|---|---|---|---:|---|---|
| P1 | `Q5`: هل الشخصية لاعب كرة قدم؟ | `Q654`: هل الشخصية لاعبة كرة قدم؟ | Yes | `0.98` | `300` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q473`: هل كانت الشخصية سياسية أو رئيس دولة؟ | `Q482`: هل كانت الشخصية سياسية ورئيس دولة؟ | Yes | `0.971` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q23`: هل الشخصية بطل القصة الرئيسي؟ | `Q323`: هل الشخصية بطلة القصة الرئيسية؟ | Yes | `0.967` | `259` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q623`: هل الشخصية ممثل سينمائي؟ | `Q653`: هل الشخصية ممثلة سينمائية؟ | Yes | `0.96` | `7` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q23`: هل الشخصية بطل القصة الرئيسي؟ | `Q518`: هل الشخصية هي بطل القصة الرئيسي؟ | Yes | `0.951` | `259` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q588`: هل تنتمي الشخصية إلى عالم دي سي كوميكس (DC)؟ | `Q602`: هل تنتمي الشخصية إلى عالم دي سي كوميكس؟ | Yes | `0.951` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q427`: هل الشخصية من ألعاب الفيديو في الأصل؟ | `Q319`: هل الشخصية من عالم ألعاب الفيديو في الأصل؟ | Yes | `0.937` | `8` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q363`: هل عاشت الشخصية قبل القرن العشرين؟ | `Q486`: هل عاشت الشخصية في القرن العشرين؟ | Yes | `0.925` | `7` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q489`: هل الشخصية أوروبية أو أمريكية؟ | `Q573`: هل كانت الشخصية أوروبية أو أمريكية؟ | Yes | `0.923` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q535`: هل تنتمي الشخصية إلى عالم الأنمي والمانغا في الأصل؟ | `Q437`: هل تنتمي الشخصية إلى عالم الأنمي الياباني في الأصل؟ | Yes | `0.922` | `2` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q323`: هل الشخصية بطلة القصة الرئيسية؟ | `Q518`: هل الشخصية هي بطل القصة الرئيسي؟ | Yes | `0.921` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q319`: هل الشخصية من عالم ألعاب الفيديو في الأصل؟ | `Q425`: هل الشخصية من شخصيات ألعاب الفيديو في الأصل؟ | Yes | `0.907` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q401`: هل تنتمي الشخصية إلى عالم الأنمي والمانغا؟ | `Q535`: هل تنتمي الشخصية إلى عالم الأنمي والمانغا في الأصل؟ | Yes | `0.903` | `8` / `2` / `+2` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q437`: هل تنتمي الشخصية إلى عالم الأنمي الياباني في الأصل؟ | `Q449`: هل تنتمي الشخصية إلى عالم الأنمي الياباني؟ | Yes | `0.903` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q146`: هل الشخصية من عالم الأبطال الخارقين (مارفل أو دي سي)؟ | `Q587`: هل تنتمي الشخصية إلى عالم الأبطال الخارقين (مارفل أو دي سي)؟ | Yes | `0.901` | `241` / `2` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q583`: هل الشخصية عربية أو مصرية؟ | `Q370`: هل الشخصية عربية أو مصرية الأصل؟ | Yes | `0.897` | `1` / `0` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q608`: هل الشخصية على قيد الحياة في نهاية القصة؟ | `Q321`: هل بقيت الشخصية على قيد الحياة بنهاية القصة؟ | Yes | `0.894` | `1` / `0` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q500`: هل تنتمي الشخصية إلى عالم مارفل؟ | `Q502`: هل تنتمي الشخصية إلى عالم مارفل (Marvel)؟ | Yes | `0.889` | `2` / `2` / `+2` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q320`: هل الشخصية عربية أو مصرية الجنسية؟ | `Q657`: هل الشخصية مصرية أو عربية الجنسية؟ | Yes | `0.882` | `4` / `3` / `+3` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q243`: هل الشخصية من عالم ألعاب الفيديو؟ | `Q319`: هل الشخصية من عالم ألعاب الفيديو في الأصل؟ | Yes | `0.88` | `243` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q544`: هل تستخدم الشخصية الأسلحة النارية أو السيوف كسلاح رئيسي؟ | `Q604`: هل تستخدم الشخصية الأسلحة النارية أو السيوف؟ | Yes | `0.88` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q9`: هل الشخصية عالم أو مخترع؟ | `Q372`: هل الشخصية عالم فيزياء أو مخترع؟ | Yes | `0.877` | `288` / `0` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q10`: هل الشخصية على قيد الحياة حالياً؟ | `Q614`: هل الشخصية على قيد الحياة حالياً في القصة؟ | Yes | `0.877` | `251` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q245`: هل الشخصية بطل خارق من عالم دي سي كوميكس؟ | `Q636`: هل الشخصية من عالم دي سي كوميكس؟ | Yes | `0.877` | `246` / `1` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q480`: هل الشخصية عالم فيزياء أو مخترع في الأصل؟ | `Q372`: هل الشخصية عالم فيزياء أو مخترع؟ | Yes | `0.877` | `1` / `0` / `+0` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q320`: هل الشخصية عربية أو مصرية الجنسية؟ | `Q583`: هل الشخصية عربية أو مصرية؟ | Yes | `0.867` | `4` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q319`: هل الشخصية من عالم ألعاب الفيديو في الأصل؟ | `Q412`: هل تنتمي الشخصية إلى ألعاب الفيديو في الأصل؟ | Yes | `0.86` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q352`: هل الشخصية ممثل سينمائي في المقام الأول؟ | `Q472`: هل الشخصية ممثلة سينمائية في الأصل؟ | Yes | `0.853` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q527`: هل تنتمي الشخصية إلى عالم مارفل أو دي سي؟ | `Q546`: هل الشخصية من عالم مارفل أو دي سي؟ | Yes | `0.853` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |
| P1 | `Q472`: هل الشخصية ممثلة سينمائية في الأصل؟ | `Q653`: هل الشخصية ممثلة سينمائية؟ | Yes | `0.852` | `1` / `1` / `+1` | near-identical phrasing with minor grammar/filler differences |

## 4. Poor-Coverage Questions

- **Dead (`0` known answers):** `37` questions
- **Single-entity (`1` known answer):** `289` questions
- **Zero-variance (`>= 2` known, single polarity):** `20` questions
- **Low-coverage two-sided (`< 20` known):** `10` questions

### Top Priority Real-Person Relevant Poor-Coverage Questions (Sample of 25)

| Priority | Category | Question | Known | Pos / Neg | Reason |
|---|---|---|---:|---|---|
| P1 | `dead_zero_known` | `Q321`: هل بقيت الشخصية على قيد الحياة بنهاية القصة؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q340`: هل الشخصية أمريكية الانتماء؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q370`: هل الشخصية عربية أو مصرية الأصل؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q372`: هل الشخصية عالم فيزياء أو مخترع؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q390`: هل الشخصية من عالم دي سي كومكس (DC Comics)؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q391`: هل ترتبط الشخصية بعالم باتمان والجوكر؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q392`: هل كانت الشخصية طبيبة نفسية قبل تحولها؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P1 | `dead_zero_known` | `Q559`: هل اشتهرت الشخصية بأفلام الأكشن والإثارة في السينما المصرية؟ | `0` (`0.0%`) | `0` / `0` | 0 known entity weights; never contributes to inference |
| P2 | `low_coverage_two_sided` | `Q363`: هل عاشت الشخصية قبل القرن العشرين؟ | `7` (`2.3%`) | `3` / `4` | Low coverage (2.3%) despite having both positive and negative examples |
| P2 | `low_coverage_two_sided` | `Q400`: هل الشخصية أمريكية الجنسية؟ | `3` (`0.99%`) | `2` / `1` | Low coverage (0.99%) despite having both positive and negative examples |
| P2 | `low_coverage_two_sided` | `Q401`: هل تنتمي الشخصية إلى عالم الأنمي والمانغا؟ | `8` (`2.63%`) | `4` / `4` | Low coverage (2.63%) despite having both positive and negative examples |
| P2 | `low_coverage_two_sided` | `Q451`: هل الشخصية عربية الجنسية؟ | `10` (`3.29%`) | `2` / `8` | Low coverage (3.29%) despite having both positive and negative examples |
| P2 | `low_coverage_two_sided` | `Q492`: هل تنتمي الشخصية إلى عالم دي سي (DC Comics)؟ | `2` (`0.66%`) | `1` / `1` | Low coverage (0.66%) despite having both positive and negative examples |
| P2 | `low_coverage_two_sided` | `Q623`: هل الشخصية ممثل سينمائي؟ | `7` (`2.3%`) | `1` / `6` | Low coverage (2.3%) despite having both positive and negative examples |
| P1 | `single_entity_known` | `Q319`: هل الشخصية من عالم ألعاب الفيديو في الأصل؟ | `1` (`0.33%`) | `0` / `1` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q323`: هل الشخصية بطلة القصة الرئيسية؟ | `1` (`0.33%`) | `1` / `0` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q337`: هل بقيت الشخصية على قيد الحياة بنهاية قصتها؟ | `1` (`0.33%`) | `0` / `1` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q350`: هل اشتهرت الشخصية بغناء القصائد العربية الفصحى؟ | `1` (`0.33%`) | `1` / `0` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q352`: هل الشخصية ممثل سينمائي في المقام الأول؟ | `1` (`0.33%`) | `0` / `1` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q373`: هل الشخصية خيالية أو من عالم الأنمي؟ | `1` (`0.33%`) | `0` / `1` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q376`: هل الشخصية عالم ومخترع ومهندس موسوعي؟ | `1` (`0.33%`) | `1` / `0` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q380`: هل الشخصية مغني أو لاعب كرة قدم؟ | `1` (`0.33%`) | `0` / `1` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q389`: هل الشخصية بطل رئيسي في قصصها الخاصة؟ | `1` (`0.33%`) | `1` / `0` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `single_entity_known` | `Q403`: هل تُعد الشخصية من الأشرار أو الخصوم الرئيسيين في قصتها؟ | `1` (`0.33%`) | `1` / `0` | Only 1 known entity; ~known likelihood smoothing neutralizes separation |
| P1 | `zero_variance_multi` | `Q320`: هل الشخصية عربية أو مصرية الجنسية؟ | `4` (`1.32%`) | `0` / `4` | One-sided coverage (4 known, pos=0, neg=4); cannot split entities |

## 5. Hard-to-Distinguish Entities & Real-Person Confusion Clusters

Real people account for the highest failure rates and longest games (`25.11` avg questions vs `13.15` for fictional characters). Below are non-duplicate entity clusters tied across `>= 20` shared known questions with `0` strong differences.

1. **[P0] Real Person Cluster (12 entities, avg `60.7` known):** `2` ليونيل ميسي (64k), `63` كريستيانو رونالدو (Cristiano Ronaldo) (64k), `80` لوكا بارالدي (46k), `117` أشرف حكيمي (Achraf Hakimi) (56k), `125` رياض محرز (Riyad Mahrez) (56k), `134` ياسين بونو (Yassine Bounou) (56k), `163` كريم بنزيما (Karim Benzema) (59k), `164` زين الدين زيدان (Zinedine Zidane) (59k), `183` كيليان مبابي (Kylian Mbappé) (59k), `200` نيمار جونيور (Neymar Jr.) (75k), `254` سيرجيو راموس (Sergio Ramos) (75k), `293` فينيسيوس جونيور (Vinícius Júnior) (59k)
2. **[P0] Real Person Cluster (8 entities, avg `55.9` known):** `75` جياوتسي (مخرج رسوم متحركة) (45k), `76` رامون مارتن تشافيز (46k), `83` محمد سعيد الضنحاني (46k), `118` كيانو ريفز (Keanu Reeves) (56k), `182` أبو فلة (AboFlah) (59k), `199` كاظم الساهر (Kadim Al Saher) (72k), `280` كاظم الساهر (Kadim Al Sahir) (64k), `295` حسين الجسمي (Hussain Al Jassmi) (59k)
3. **[P0] Real Person Cluster (6 entities, avg `55.5` known):** `78` فانيسا كاسويل (46k), `79` سوزان فولبيني (45k), `126` فيروز (Fairuz) (56k), `135` إيما واتسون (Emma Watson) (56k), `209` نانسي عجرم (Nancy Ajram) (71k), `237` أصالة نصري (Assala Nasri) (59k)
4. **[P0] Real Person Cluster (5 entities, avg `54.2` known):** `1` محمد صلاح (64k), `110` آدم العبد (46k), `111` أحمد أبو الفتوح (46k), `112` أحمد أيمن منصور (46k), `151` محمد أبو تريكة (Mohamed Aboutrika) (69k)
5. **[P0] Real Person Cluster (5 entities, avg `49.2` known):** `68` نجيب محفوظ (64k), `88` حسين فوزي (45k), `95` سعيد عبد الفتاح عاشور (45k), `97` سمير أمين (46k), `102` عبد الحميد صبرة (46k)
6. **[P0] Real Person Cluster (5 entities, avg `45.2` known):** `87` أحمد سعفان (45k), `90` حلمي نصر (45k), `101` عبد الحميد الشامي (45k), `104` عبد العال حسن مباشر (46k), `106` علي حلمي (45k)
7. **[P0] Real Person Cluster (5 entities, avg `57.8` known):** `99` عادل إسكندر (46k), `140` عادل إمام (Adel Emam) (58k), `142` أحمد الغندور / الدحيح (Ahmed El-Ghandour / El Da7ee7) (58k), `162` أحمد حلمي (Ahmed Helmy) (68k), `219` محمد هنيدي (Mohamed Henedy) (59k)
8. **[P0] Real Person Cluster (4 entities, avg `59.0` known):** `127` صلاح الدين الأيوبي (Saladin) (59k), `179` يوليوس قيصر (Julius Caesar) (59k), `201` الإسكندر الأكبر (Alexander the Great) (59k), `212` جنكيز خان (Genghis Khan) (59k)
9. **[P0] Real Person Cluster (3 entities, avg `47.7` known):** `3` أحمد زويل (52k), `91` رشاد خليفة (45k), `107` علي مصطفى مشرفة (46k)
10. **[P0] Real Person Cluster (3 entities, avg `61.7` known):** `181` أحمد السقا (Ahmed El Sakka) (63k), `236` كريم عبد العزيز (Karim Abdel Aziz) (59k), `255` أحمد عز (Ahmed Ezz) (63k)
11. **[P0] Real Person Cluster (2 entities, avg `55.0` known):** `66` إيلون ماسك (Elon Musk) (64k), `73` إس إم نذر الإسلام (46k)
12. **[P0] Real Person Cluster (2 entities, avg `45.0` known):** `77` سايوتي أبو بكر (45k), `82` ماميتيانا راجوناريسون (45k)
13. **[P0] Real Person Cluster (2 entities, avg `51.0` known):** `85` غوستاف شرادر (46k), `136` الخوارزمي (Al-Khwarizmi) (56k)
14. **[P0] Real Person Cluster (2 entities, avg `45.5` known):** `103` عبد الحميد مدكور (45k), `108` عمر عبد الكافي (46k)
15. **[P0] Real Person Cluster (2 entities, avg `67.5` known):** `220` بيليه (Pelé) (59k), `230` دييغو مارادونا (Diego Maradona) (76k)
16. **[P2] Fictional Cluster (2 entities, avg `58.0` known):** `171` سي جيه / كارل جونسون (Carl CJ Johnson) (59k), `217` ناثان دريك (Nathan Drake) (57k)
17. **[P2] Fictional Cluster (2 entities, avg `58.0` known):** `218` تريفور فيليبس (Trevor Philips) (57k), `292` العميل 47 (Agent 47) (59k)

### Ultra-Sparse Entities (`< 25` Known Answers, Real-Person Prioritized)

| Entity | Real? | Known Answers | Description |
|---|---|---:|---|
| `299`: راغب علامة (Ragheb Alama) | Yes | `14` | مغني لبناني شهير ملقب بالسوبر ستار |
| `300`: يسرا (Youssra) | Yes | `14` | ممثلة مصرية شهيرة وأيقونة السينما العربية |
| `301`: نور ستارز (Noor Stars) | Yes | `14` | يوتيوبر وصانعة محتوى عربية شهيرة |
| `303`: دونكي كونغ (Donkey Kong) | No | `13` | غوريلا شهيرة من ألعاب شركة نينتندو |
| `302`: إلفن (Eleven) | No | `14` | بطلة مسلسل أشياء غريبة الخارقة |
| `305`: نامي (Nami) | No | `14` | ملاحة قراصنة قبعة القش بون بيس |
| `288`: دكتور دوم (Doctor Doom) | No | `15` | عدو الأربعة المذهلين وحاكم لاتفيريا المقنع |
| `289`: سوبرغيرل (Supergirl) | No | `15` | بطلة خارقة ابنة عم سوبرمان |
| `304`: الأميرة زيلدا (Princess Zelda) | No | `15` | أميرة مملكة هايرول في أسطورة زيلدا |
| `306`: إيرين ييغر (Eren Yeager) | No | `15` | بطل أنمي هجوم العمالقة المتحول لعملاق |
| `307`: كاتسوكي باكوغو (Katsuki Bakugo) | No | `16` | طالب مقاتل بقوة الانفجارات بأكاديمية بطلي |
| `308`: ماغنيتو (Magneto) | No | `17` | متحول قوي يتحكم بالمعادن في مارفل |
| `309`: دارديفيل (Daredevil) | No | `19` | محامٍ أعمى وبطل خارق في مارفل |

## 6. Suggested Corrections & Missing Knowledge Entries (Human Review Queue)

### 6.1 Cluster-Splitting Questions to Boost Real-Person Accuracy

- **[P0] لاعبي كرة القدم (Footballers)** — *12 real-person entities currently tie with 0 strong differences* (e.g., ليونيل ميسي, كريستيانو رونالدو (Cristiano Ronaldo), لوكا بارالدي, أشرف حكيمي (Achraf Hakimi), رياض محرز (Riyad Mahrez))
  - Proposed question: `هل لعبت الشخصية أو اشتهرت في مركز الهجوم أو الجناح؟`
  - Proposed question: `هل تحمل الشخصية الجنسية العربية أو تنتمي لمنتخب عربي؟`
  - Proposed question: `هل فازت الشخصية بجائزة الكرة الذهبية (Ballon d'Or)؟`
  - Proposed question: `هل لعبت الشخصية لنادي ريال مدريد في مسيرتها؟`
  - Proposed question: `هل اعتزلت الشخصية اللعب وتعمل أو عملت في التدريب؟`
- **[P0] المطربين والمشاهير العرب (Arab Singers & Public Figures)** — *8 real-person entities currently tie with 0 strong differences* (e.g., جياوتسي (مخرج رسوم متحركة), رامون مارتن تشافيز, محمد سعيد الضنحاني, كيانو ريفز (Keanu Reeves), أبو فلة (AboFlah))
  - Proposed question: `هل تحمل الشخصية الجنسية الخليجية أو العراقية؟`
  - Proposed question: `هل اشتهرت الشخصية باللون الطربي الكلاسيكي أو القصائد الفصحى؟`
  - Proposed question: `هل شاركت الشخصية كعضو لجنة تحكيم في برامج المواهب الغنائية؟`
  - Proposed question: `هل الشخصية أنثى؟`
- **[P0] المطربين والمشاهير العرب (Arab Singers & Public Figures)** — *6 real-person entities currently tie with 0 strong differences* (e.g., فانيسا كاسويل, سوزان فولبيني, فيروز (Fairuz), إيما واتسون (Emma Watson), نانسي عجرم (Nancy Ajram))
  - Proposed question: `هل تحمل الشخصية الجنسية الخليجية أو العراقية؟`
  - Proposed question: `هل اشتهرت الشخصية باللون الطربي الكلاسيكي أو القصائد الفصحى؟`
  - Proposed question: `هل شاركت الشخصية كعضو لجنة تحكيم في برامج المواهب الغنائية؟`
  - Proposed question: `هل الشخصية أنثى؟`
- **[P0] لاعبي كرة القدم (Footballers)** — *5 real-person entities currently tie with 0 strong differences* (e.g., محمد صلاح, آدم العبد, أحمد أبو الفتوح, أحمد أيمن منصور, محمد أبو تريكة (Mohamed Aboutrika))
  - Proposed question: `هل لعبت الشخصية أو اشتهرت في مركز الهجوم أو الجناح؟`
  - Proposed question: `هل تحمل الشخصية الجنسية العربية أو تنتمي لمنتخب عربي؟`
  - Proposed question: `هل فازت الشخصية بجائزة الكرة الذهبية (Ballon d'Or)؟`
  - Proposed question: `هل لعبت الشخصية لنادي ريال مدريد في مسيرتها؟`
  - Proposed question: `هل اعتزلت الشخصية اللعب وتعمل أو عملت في التدريب؟`
- **[P0] العلماء والباحثين (Scientists & Scholars)** — *5 real-person entities currently tie with 0 strong differences* (e.g., نجيب محفوظ, حسين فوزي, سعيد عبد الفتاح عاشور, سمير أمين, عبد الحميد صبرة)
  - Proposed question: `هل فازت الشخصية بجائزة نوبل؟`
  - Proposed question: `هل تخصصت الشخصية في الفيزياء أو الكيمياء أو الرياضيات؟`
  - Proposed question: `هل عاشت الشخصية في العصر الإسلامي الذهبي (قبل العصر الحديث)؟`
  - Proposed question: `هل تحمل الشخصية الجنسية المصرية؟`
- **[P0] العلماء والباحثين (Scientists & Scholars)** — *5 real-person entities currently tie with 0 strong differences* (e.g., أحمد سعفان, حلمي نصر, عبد الحميد الشامي, عبد العال حسن مباشر, علي حلمي)
  - Proposed question: `هل فازت الشخصية بجائزة نوبل؟`
  - Proposed question: `هل تخصصت الشخصية في الفيزياء أو الكيمياء أو الرياضيات؟`
  - Proposed question: `هل عاشت الشخصية في العصر الإسلامي الذهبي (قبل العصر الحديث)؟`
  - Proposed question: `هل تحمل الشخصية الجنسية المصرية؟`
- **[P0] الممثلين العرب (Arab Actors)** — *5 real-person entities currently tie with 0 strong differences* (e.g., عادل إسكندر, عادل إمام (Adel Emam), أحمد الغندور / الدحيح (Ahmed El-Ghandour / El Da7ee7), أحمد حلمي (Ahmed Helmy), محمد هنيدي (Mohamed Henedy))
  - Proposed question: `هل اشتهرت الشخصية بأدوار الأكشن والحركة في السينما؟`
  - Proposed question: `هل اشتهرت الشخصية في الأساس بالأدوار الكوميدية والمسرحية؟`
  - Proposed question: `هل بدأت الشخصية شهرتها في التسعينيات أو ما قبلها؟`
  - Proposed question: `هل الشخصية أنثى (ممثلة)؟`
- **[P0] القادة والشخصيات التاريخية (Historical Leaders)** — *4 real-person entities currently tie with 0 strong differences* (e.g., صلاح الدين الأيوبي (Saladin), يوليوس قيصر (Julius Caesar), الإسكندر الأكبر (Alexander the Great), جنكيز خان (Genghis Khan))
  - Proposed question: `هل حكمت الشخصية أو قادت جيوشاً في العالم الإسلامي؟`
  - Proposed question: `هل عاشت الشخصية في العصور القديمة (قبل الميلاد)؟`
  - Proposed question: `هل اشتهرت الشخصية في قارة آسيا في الأصل؟`
- **[P0] العلماء والباحثين (Scientists & Scholars)** — *3 real-person entities currently tie with 0 strong differences* (e.g., أحمد زويل, رشاد خليفة, علي مصطفى مشرفة)
  - Proposed question: `هل فازت الشخصية بجائزة نوبل؟`
  - Proposed question: `هل تخصصت الشخصية في الفيزياء أو الكيمياء أو الرياضيات؟`
  - Proposed question: `هل عاشت الشخصية في العصر الإسلامي الذهبي (قبل العصر الحديث)؟`
  - Proposed question: `هل تحمل الشخصية الجنسية المصرية؟`
- **[P0] الممثلين العرب (Arab Actors)** — *3 real-person entities currently tie with 0 strong differences* (e.g., أحمد السقا (Ahmed El Sakka), كريم عبد العزيز (Karim Abdel Aziz), أحمد عز (Ahmed Ezz))
  - Proposed question: `هل اشتهرت الشخصية بأدوار الأكشن والحركة في السينما؟`
  - Proposed question: `هل اشتهرت الشخصية في الأساس بالأدوار الكوميدية والمسرحية؟`
  - Proposed question: `هل بدأت الشخصية شهرتها في التسعينيات أو ما قبلها؟`
  - Proposed question: `هل الشخصية أنثى (ممثلة)؟`
- **[P0] Real-person confusion cluster** — *2 real-person entities currently tie with 0 strong differences* (e.g., إيلون ماسك (Elon Musk), إس إم نذر الإسلام)
  - Proposed question: `هل حصلت الشخصية على جائزة دولية كبرى أو لقب عالمي مشهور؟`
  - Proposed question: `هل تنتمي الشخصية إلى نفس الدولة أو الحقبة الزمنية لبقية المجموعة؟`
- **[P0] Real-person confusion cluster** — *2 real-person entities currently tie with 0 strong differences* (e.g., سايوتي أبو بكر, ماميتيانا راجوناريسون)
  - Proposed question: `هل حصلت الشخصية على جائزة دولية كبرى أو لقب عالمي مشهور؟`
  - Proposed question: `هل تنتمي الشخصية إلى نفس الدولة أو الحقبة الزمنية لبقية المجموعة؟`
- **[P0] العلماء والباحثين (Scientists & Scholars)** — *2 real-person entities currently tie with 0 strong differences* (e.g., غوستاف شرادر, الخوارزمي (Al-Khwarizmi))
  - Proposed question: `هل فازت الشخصية بجائزة نوبل؟`
  - Proposed question: `هل تخصصت الشخصية في الفيزياء أو الكيمياء أو الرياضيات؟`
  - Proposed question: `هل عاشت الشخصية في العصر الإسلامي الذهبي (قبل العصر الحديث)؟`
  - Proposed question: `هل تحمل الشخصية الجنسية المصرية؟`
- **[P0] Real-person confusion cluster** — *2 real-person entities currently tie with 0 strong differences* (e.g., عبد الحميد مدكور, عمر عبد الكافي)
  - Proposed question: `هل حصلت الشخصية على جائزة دولية كبرى أو لقب عالمي مشهور؟`
  - Proposed question: `هل تنتمي الشخصية إلى نفس الدولة أو الحقبة الزمنية لبقية المجموعة؟`
- **[P0] لاعبي كرة القدم (Footballers)** — *2 real-person entities currently tie with 0 strong differences* (e.g., بيليه (Pelé), دييغو مارادونا (Diego Maradona))
  - Proposed question: `هل لعبت الشخصية أو اشتهرت في مركز الهجوم أو الجناح؟`
  - Proposed question: `هل تحمل الشخصية الجنسية العربية أو تنتمي لمنتخب عربي؟`
  - Proposed question: `هل فازت الشخصية بجائزة الكرة الذهبية (Ballon d'Or)؟`
  - Proposed question: `هل لعبت الشخصية لنادي ريال مدريد في مسيرتها؟`
  - Proposed question: `هل اعتزلت الشخصية اللعب وتعمل أو عملت في التدريب؟`

### 6.2 Priority Missing Knowledge Backfill Queue (Real-Person Sparse & Tied Entities)

| Priority | Entity | Question | Suggested Value (Review) | Reason |
|---|---|---|---|---|
| P0 | `299`: راغب علامة (Ragheb Alama) | `Q195`: هل عاشت الشخصية أو اشتهرت قبل القرن العشرين (عصر قديم أو عثماني)؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (293 known) |
| P0 | `299`: راغب علامة (Ragheb Alama) | `Q101`: هل تنتمي الشخصية إلى عالم الفانتازيا والسحر في العصور الوسطى؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `299`: راغب علامة (Ragheb Alama) | `Q192`: هل الشخصية رجل دين أو عالم في العلوم الإسلامية؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `299`: راغب علامة (Ragheb Alama) | `Q9`: هل الشخصية عالم أو مخترع؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (288 known) |
| P0 | `300`: يسرا (Youssra) | `Q195`: هل عاشت الشخصية أو اشتهرت قبل القرن العشرين (عصر قديم أو عثماني)؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (293 known) |
| P0 | `300`: يسرا (Youssra) | `Q101`: هل تنتمي الشخصية إلى عالم الفانتازيا والسحر في العصور الوسطى؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `300`: يسرا (Youssra) | `Q192`: هل الشخصية رجل دين أو عالم في العلوم الإسلامية؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `300`: يسرا (Youssra) | `Q9`: هل الشخصية عالم أو مخترع؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (288 known) |
| P0 | `301`: نور ستارز (Noor Stars) | `Q195`: هل عاشت الشخصية أو اشتهرت قبل القرن العشرين (عصر قديم أو عثماني)؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (293 known) |
| P0 | `301`: نور ستارز (Noor Stars) | `Q101`: هل تنتمي الشخصية إلى عالم الفانتازيا والسحر في العصور الوسطى؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `301`: نور ستارز (Noor Stars) | `Q192`: هل الشخصية رجل دين أو عالم في العلوم الإسلامية؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (290 known) |
| P0 | `301`: نور ستارز (Noor Stars) | `Q9`: هل الشخصية عالم أو مخترع؟ | _Needs verification_ | Real-person entity (14 known answers) lacks coverage on high-impact question (288 known) |
| P1 | `80`: لوكا بارالدي | `Q245`: هل الشخصية بطل خارق من عالم دي سي كوميكس؟ | _Needs verification_ | Real-person entity (46 known answers) lacks coverage on high-impact question (246 known) |
| P1 | `80`: لوكا بارالدي | `Q244`: هل الشخصية بطل خارق من عالم مارفل؟ | _Needs verification_ | Real-person entity (46 known answers) lacks coverage on high-impact question (245 known) |
| P1 | `80`: لوكا بارالدي | `Q247`: هل الشخصية مغني أو موسيقي؟ | _Needs verification_ | Real-person entity (46 known answers) lacks coverage on high-impact question (244 known) |
| P1 | `80`: لوكا بارالدي | `Q243`: هل الشخصية من عالم ألعاب الفيديو؟ | _Needs verification_ | Real-person entity (46 known answers) lacks coverage on high-impact question (243 known) |
| P1 | `117`: أشرف حكيمي (Achraf Hakimi) | `Q146`: هل الشخصية من عالم الأبطال الخارقين (مارفل أو دي سي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (241 known) |
| P1 | `117`: أشرف حكيمي (Achraf Hakimi) | `Q147`: هل الشخصية من عالم المسلسلات أو الأفلام الغربية (غير الأنمي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (233 known) |
| P1 | `117`: أشرف حكيمي (Achraf Hakimi) | `Q143`: هل الشخصية رجل أعمال أو مؤسس شركة تكنولوجيا؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (228 known) |
| P1 | `117`: أشرف حكيمي (Achraf Hakimi) | `Q144`: هل الشخصية طبيب أو جراح؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (163 known) |
| P1 | `125`: رياض محرز (Riyad Mahrez) | `Q146`: هل الشخصية من عالم الأبطال الخارقين (مارفل أو دي سي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (241 known) |
| P1 | `125`: رياض محرز (Riyad Mahrez) | `Q147`: هل الشخصية من عالم المسلسلات أو الأفلام الغربية (غير الأنمي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (233 known) |
| P1 | `125`: رياض محرز (Riyad Mahrez) | `Q143`: هل الشخصية رجل أعمال أو مؤسس شركة تكنولوجيا؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (228 known) |
| P1 | `125`: رياض محرز (Riyad Mahrez) | `Q144`: هل الشخصية طبيب أو جراح؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (163 known) |
| P1 | `134`: ياسين بونو (Yassine Bounou) | `Q146`: هل الشخصية من عالم الأبطال الخارقين (مارفل أو دي سي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (241 known) |
| P1 | `134`: ياسين بونو (Yassine Bounou) | `Q147`: هل الشخصية من عالم المسلسلات أو الأفلام الغربية (غير الأنمي)؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (233 known) |
| P1 | `134`: ياسين بونو (Yassine Bounou) | `Q143`: هل الشخصية رجل أعمال أو مؤسس شركة تكنولوجيا؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (228 known) |
| P1 | `134`: ياسين بونو (Yassine Bounou) | `Q144`: هل الشخصية طبيب أو جراح؟ | _Needs verification_ | Real-person entity (56 known answers) lacks coverage on high-impact question (163 known) |
| P1 | `163`: كريم بنزيما (Karim Benzema) | `Q23`: هل الشخصية بطل القصة الرئيسي؟ | _Needs verification_ | Real-person entity (59 known answers) lacks coverage on high-impact question (259 known) |
| P1 | `163`: كريم بنزيما (Karim Benzema) | `Q144`: هل الشخصية طبيب أو جراح؟ | _Needs verification_ | Real-person entity (59 known answers) lacks coverage on high-impact question (163 known) |

### 6.3 Weight Discretization Suggestions (First 20 of 39)

| Entity | Question | Current | Suggested | Reason |
|---|---|---:|---:|---|
| `3`: أحمد زويل | `Q34`: هل شعر الشخصية أبيض أو فضي اللون؟ | `0.3` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `4`: ألبرت أينشتاين | `Q37`: هل ترتبط قصة الشخصية بالسفر عبر الزمن أو إرسال رسائل للماضي؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `6`: أيزن سوسكي | `Q10`: هل الشخصية على قيد الحياة حالياً؟ | `0.875` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `6`: أيزن سوسكي | `Q27`: هل الشخصية محققة أو معروفة بذكائها الخارق في الاستنتاج؟ | `0.6667` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `6`: أيزن سوسكي | `Q35`: هل تستخدم الشخصية الكهرباء أو البرق في القتال؟ | `0.1` | `0.0` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `7`: إيرين ييغر | `Q35`: هل تستخدم الشخصية الكهرباء أو البرق في القتال؟ | `0.1` | `0.0` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `7`: إيرين ييغر | `Q37`: هل ترتبط قصة الشخصية بالسفر عبر الزمن أو إرسال رسائل للماضي؟ | `0.675` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `8`: ميكاسا أكرمان | `Q4`: هل الشخصية تمتلك قوى خارقة أو سحرية؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `8`: ميكاسا أكرمان | `Q23`: هل الشخصية بطل القصة الرئيسي؟ | `0.7` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `9`: كونان إيدوجاوا | `Q5`: هل الشخصية لاعب كرة قدم؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `9`: كونان إيدوجاوا | `Q35`: هل تستخدم الشخصية الكهرباء أو البرق في القتال؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `10`: باتمان | `Q9`: هل الشخصية عالم أو مخترع؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `10`: باتمان | `Q27`: هل الشخصية محققة أو معروفة بذكائها الخارق في الاستنتاج؟ | `0.8` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `10`: باتمان | `Q35`: هل تستخدم الشخصية الكهرباء أو البرق في القتال؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `12`: لايت ياغامي (Light Yagami / Kira) | `Q4`: هل الشخصية تمتلك قوى خارقة أو سحرية؟ | `0.8` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `12`: لايت ياغامي (Light Yagami / Kira) | `Q7`: هل الشخصية شريرة أو عدوة للبطل؟ | `0.9` | `1.0` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `12`: لايت ياغامي (Light Yagami / Kira) | `Q31`: هل تمتلك الشخصية قدرة في عينيها؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `13`: إدوارد إلريك (Edward Elric) | `Q9`: هل الشخصية عالم أو مخترع؟ | `0.8` | `0.75` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `13`: إدوارد إلريك (Edward Elric) | `Q26`: هل تستخدم الشخصية السيوف في القتال؟ | `0.3` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
| `13`: إدوارد إلريك (Edward Elric) | `Q35`: هل تستخدم الشخصية الكهرباء أو البرق في القتال؟ | `0.2` | `0.25` | Non-discrete legacy weight outside UI scale {0.0, 0.25, 0.75, 1.0}; prevents exact 0.98 match likelihood |
