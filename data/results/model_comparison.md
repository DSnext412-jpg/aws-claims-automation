| Model | JSON valid | Field accuracy | Critical fields | Decision match | Validation | Latency (ms) | Cost / claim (USD) |
|---|---|---|---|---|---|---|---|
| Claude 3.5 Sonnet v2 (`us.anthropic.claude-3-5-sonnet-20241022-v2:0`) | 100% | 100% | 100% | 100% | 0.90 | 3060 | 0.01100 |
| Claude 3.5 Haiku (`us.anthropic.claude-3-5-haiku-20241022-v1:0`) | 100% | 100% | 100% | 100% | 0.90 | 1201 | 0.00700 |
| Claude 3 Haiku (`anthropic.claude-3-haiku-20240307-v1:0`) | 100% | 100% | 100% | 100% | 0.85 | 870 | 0.00700 |
| Amazon Nova Pro (`amazon.nova-pro-v1:0`) | 100% | 100% | 100% | 100% | 0.90 | 1453 | 0.00700 |
| Amazon Nova Lite (`amazon.nova-lite-v1:0`) | 100% | 76% | 100% | 100% | 0.85 | 537 | 0.00600 |

**SIMULATED RESULTS - produced by the offline mock profiles, not by live Bedrock models. Run `python -m app.cli evaluate --live` on AWS for real measurements.**

Generated 2026-12-11T12:46:18+00:00 | mode: `local` | documents: CLM-2026-0001_auto_collision.txt, CLM-2026-0002_property_water_damage.txt, CLM-2026-0003_travel_medical.txt

### Per-document results


**Claude 3.5 Sonnet v2**

| Document | Fields correct | JSON | Validation | Decision |
|---|---|---|---|---|
| CLM-2026-0001_auto_collision.txt | 7/7 | yes | 1.00 | auto_approve |
| CLM-2026-0002_property_water_damage.txt | 7/7 | yes | 0.70 | human_review |
| CLM-2026-0003_travel_medical.txt | 7/7 | yes | 1.00 | auto_approve |

**Claude 3.5 Haiku**

| Document | Fields correct | JSON | Validation | Decision |
|---|---|---|---|---|
| CLM-2026-0001_auto_collision.txt | 7/7 | yes | 1.00 | auto_approve |
| CLM-2026-0002_property_water_damage.txt | 7/7 | yes | 0.70 | human_review |
| CLM-2026-0003_travel_medical.txt | 7/7 | yes | 1.00 | auto_approve |

**Claude 3 Haiku**

| Document | Fields correct | JSON | Validation | Decision |
|---|---|---|---|---|
| CLM-2026-0001_auto_collision.txt | 7/7 | yes | 0.95 | auto_approve |
| CLM-2026-0002_property_water_damage.txt | 7/7 | yes | 0.65 | human_review |
| CLM-2026-0003_travel_medical.txt | 7/7 | yes | 0.95 | auto_approve |

**Amazon Nova Pro**

| Document | Fields correct | JSON | Validation | Decision |
|---|---|---|---|---|
| CLM-2026-0001_auto_collision.txt | 7/7 | yes | 1.00 | auto_approve |
| CLM-2026-0002_property_water_damage.txt | 7/7 | yes | 0.70 | human_review |
| CLM-2026-0003_travel_medical.txt | 7/7 | yes | 1.00 | auto_approve |

**Amazon Nova Lite**

| Document | Fields correct | JSON | Validation | Decision |
|---|---|---|---|---|
| CLM-2026-0001_auto_collision.txt | 5/7 | yes | 0.95 | auto_approve |
| CLM-2026-0002_property_water_damage.txt | 6/7 | yes | 0.65 | human_review |
| CLM-2026-0003_travel_medical.txt | 5/7 | yes | 0.95 | auto_approve |