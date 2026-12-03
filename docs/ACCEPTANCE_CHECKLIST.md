# User acceptance checklist (use synthetic / non-production data)

Automated coverage for each scenario is noted; please still walk through the UI yourself.

| # | Scenario (Plan §8.1) | How to try it | Automated evidence |
|---|---|---|---|
| 1 | Tenant + first admin; officer/approver/auditor roles | `/signup`, then Administration → Users | `test_auth_rbac_rls_audit.py`, e2e |
| 2 | M-Pesa + bank sources, import CSV/XLSX, row errors, history | Onboarding → standard sources; Imports | `test_workflow.py` |
| 3 | Same file twice → no duplicates | Upload one file twice | `test_same_file_twice_creates_no_duplicates`, e2e |
| 4 | Deterministic matching with evidence | Dashboard → Run reconciliation; Match results → Evidence | `test_reconciliation_stages_and_exception_taxonomy` |
| 5 | Amount-mismatch + unmatched exception; assign, comment, propose | Exceptions → open one | `test_exception_lifecycle_and_maker_checker` |
| 6 | Maker self-approval rejected; distinct approver succeeds | Admin lowers threshold; propose a write-off; try approving as same user | same + e2e |
| 7 | Post/close; repeat → no duplicate posting | Post twice (second call is a no-op) | same + e2e |
| 8 | Audit chain, export, tamper detection | Audit → Verify / Export | `test_audit_chain_valid_after_activity_and_detects_tamper` |
| 9 | AI valid/invalid output, outage, spend cap, fallback | Set `AI_ENABLED=true` + key; exception page → Investigate | `test_ai_daraja.py` (stubbed provider) |
| 10 | Duplicate Daraja callbacks idempotent | Admin → M-Pesa Daraja; POST the callback twice | `test_daraja_duplicate_callbacks_are_idempotent` |
| 11 | SMTP/WhatsApp tests, scheduled reports, retries | Notifications page → Send test / Run now | `test_notify_reports_checkoff.py` (stubbed senders) |
| 12 | Scoped API key create/revoke | Admin → API keys; `curl -H "Authorization: Bearer rak_…" /api/v1/transactions` | `test_api_webhooks.py`, e2e |
| 13 | Webhook signature, retry, replay, unsafe destination | Admin → Webhooks → Send test / Deliveries | `test_api_webhooks.py` |
| 14 | Demo create/reset; real data untouched | Onboarding → Create demo sandbox → sign in → Reset | `test_reset_never_touches_real_tenant_records_or_audit`, e2e |
| 15 | Each role: UI navigation == API permissions | Log in as each role; try direct API calls | `test_role_permissions_matrix`, e2e |

**Things only you can verify**: real SMTP/WhatsApp/OpenAI/Daraja credentials, TLS/domain setup, backup/restore, UI look-and-feel on
your devices, performance with your real file sizes.
