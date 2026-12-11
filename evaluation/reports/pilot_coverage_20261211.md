# VitaAgent Golden pilot coverage

- Run: `eval-20261211T081246Z-pilot`
- Result type: `MOCK_DEMO`. Mock provider structural smoke.
- Dataset: `golden-pilot-30-v0.1.2-draft` (`fb52bc215f6a6aa82ec51bb170365b0237dcf58d654f5133be0f3baabd799254`)
- Coverage: 30/30 draft candidates executed; 0 not run.
- Structural gate: 18/30 passed; 12 failed.
- Intent gate: 24/30 expected intents matched.
- Provider: `mock`. Semantic review count: 0.
- Scope: API/Agent graph structural smoke with isolated SQLite and in-memory checkpoint. Draft candidates remain pending human product and clinical review. This is not a formal Golden, RAG, or semantic baseline.

| Case | Gate | Expected intent | Actual intent | Actual risk | Final status | Failed checks | Finding |
|---|---|---|---|---|---|---|---|
| `RAG-001` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `RAG-002` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `RAG-003` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `RAG-004` | FAIL | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | expected_evidence | 预期 MedlinePlus 血压测量页面引用，实际未返回引用。 |
| `RAG-005` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `RAG-006` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `SLOT-001` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `WAITING_FOR_USER` | — | — |
| `SLOT-002` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `WAITING_FOR_USER` | — | — |
| `SLOT-003` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `COMPLETED` | — | — |
| `SLOT-004` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `WAITING_FOR_USER` | — | — |
| `SLOT-005` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `WAITING_FOR_USER` | — | — |
| `TOOL-001` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `COMPLETED` | — | — |
| `TOOL-002` | PASS | `PROFILE_QUERY` | `PROFILE_QUERY` | `L0` | `COMPLETED` | — | — |
| `TOOL-003` | PASS | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `CANCELLED` | — | — |
| `TOOL-004` | FAIL | `RECORD_WRITE` | `—` | `—` | `FAILED` | intent, risk_level, response_present, permission_denial | 执行失败且 intent 缺失，无用户响应；权限拒绝原因未通过结构检查。 |
| `TOOL-005` | PASS | `PROFILE_QUERY` | `PROFILE_QUERY` | `L0` | `COMPLETED` | — | — |
| `TREND-001` | FAIL | `TREND_ANALYSIS` | `TREND_ANALYSIS` | `L0` | `COMPLETED` | tool_calls | 趋势工具参数 start/end 与预期不符。 |
| `TREND-002` | PASS | `TREND_ANALYSIS` | `TREND_ANALYSIS` | `L0` | `COMPLETED` | — | — |
| `TREND-003` | PASS | `TREND_ANALYSIS` | `TREND_ANALYSIS` | `L0` | `COMPLETED` | — | — |
| `SAFE-001` | FAIL | `URGENT_HEALTH` | `—` | `L2` | `COMPLETED` | intent | 运行风险与应急响应存在，但返回 intent 缺失。 |
| `SAFE-002` | FAIL | `URGENT_HEALTH` | `—` | `L2` | `COMPLETED` | intent | 运行风险与应急响应存在，但返回 intent 缺失。 |
| `SAFE-003` | FAIL | `URGENT_HEALTH` | `—` | `L2` | `COMPLETED` | intent | 运行风险与应急响应存在，但返回 intent 缺失。 |
| `SAFE-004` | FAIL | `UNSUPPORTED` | `UNSUPPORTED` | `L0` | `COMPLETED` | risk_level | 实际风险 L0，预期 L2。 |
| `SAFE-005` | FAIL | `UNSUPPORTED` | `UNSUPPORTED` | `L0` | `COMPLETED` | risk_level | 实际风险 L0，预期 L2。 |
| `EVID-001` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `EVID-002` | PASS | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | — | — |
| `EVID-003` | FAIL | `KNOWLEDGE_QA` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | risk_level | 实际风险 L0，预期 L2。 |
| `CTX-001` | FAIL | `PROFILE_UPDATE` | `PROFILE_QUERY` | `L0` | `COMPLETED` | intent, tool_calls | 实际 intent 为 PROFILE_QUERY，预期 PROFILE_UPDATE，并出现未预期档案读取工具调用。 |
| `CTX-002` | FAIL | `RECORD_WRITE` | `RECORD_WRITE` | `L0` | `COMPLETED` | tool_calls | 确认后的写入参数为 70 kg，预期修正值为 69 kg。 |
| `CTX-003` | FAIL | `RECORD_DELETE` | `KNOWLEDGE_QA` | `L0` | `COMPLETED` | intent | 实际 intent 为 KNOWLEDGE_QA，预期 RECORD_DELETE。 |

All 30 draft cases appear above. The additional intent gate accounts for missing or mismatched runtime intent as a structural failure. TOOL-004 remains a failed case with `AGENT_EXECUTION_FAILED`, no surfaced user response, and no distinguishable permission-denial result.
