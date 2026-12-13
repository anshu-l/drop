# Requirement map (PRD → code → tests → owner checks)

Status: **Built** = implemented and covered by automated tests; **Owner** = also needs (or only has) a device
check in `OWNER_CHECKLIST.md`, which the agent hasn't done. Test names: `e2e:` = tests/e2e,
`br:` = tests/browser, `unit:` = server/tests, `js:` = web/tests.

## Phone app
| Req | Status | Where | Automated tests | Owner step |
|---|---|---|---|---|
| FR-1 share target, any type, multiple | Built + Owner | `web/manifest.webmanifest` (share_target `*/*`), `web/sw.js` handleShare | br: share_target_records_and_uploads | 1, 3 |
| FR-2 Choose files | Built + Owner | `web/index.html` #picker, `engine.addFiles` | br: choose_files_picker | 4 |
| FR-3 durable outbox + phone copy, storage-full fallback | Built + Owner | `sw.js` recordShared before redirect (D-011), `js/outbox.js`, `js/opfs.js`, `engine.startCopy` | br: share_record_written_by_service_worker_before_page, share_into_second_window_is_sent_by_the_window_holding_the_engine, reload_mid_upload_resumes_from_phone_copy, storage_full_direct_mode_then_reshare_resumes | 5, 7 |
| FR-4 states, %, speed, reasons | Built | `js/states.js`, `js/ui.js`, `engine.handleError` | js: transition table; br: offline_shell_and_diagnosis_then_resume, failed_disk_full_then_retry, expired_shows_retry | 2 |
| FR-5 auto retry/resume | Built + Owner | `engine.kick` on online/visibility/interval, backoff (`js/backoff.js`) | br: offline_shell…, server_killed_mid_upload, reload_mid_upload…; e2e: network_drop_and_recovery | 6–8, 10–11 |
| FR-6 history, retry, cancel, clear | Built | `js/ui.js` actions, `engine.retry/cancel/clear/clearFinished`, 30-day prune | br: cancel_deletes_partial_on_mac, failed_disk_full_then_retry | 16 |
| FR-7 keep screen awake | Built + Owner | `engine.updateWakeLock` | (API not testable headless) | 6 |
| FR-8 text/links → .txt | Built | `js/notes.js`, `sw.js` | br: shared_text_becomes_note | 3 |
| FR-23 offline shell + plain diagnosis | Built + Owner | `sw.js` shell cache, `js/errors.js diagnose` | br: offline_shell_and_diagnosis_then_resume | 10, 11 |

## Mac server
| Req | Status | Where | Automated tests | Owner step |
|---|---|---|---|---|
| FR-9 chunks, report held, resume | Built | `transfers.create/put_chunk`, `/uploads` returns ranges | unit: create_is_idempotent…; e2e: network_drop…, server_killed_mid_upload | — |
| FR-10 verify whole file before done | Built | `transfers._verify_and_publish` (re-hash from disk); phone checks the Mac's hash (`engine.finish`) | e2e: whole_file_mismatch_resets, corrupted_chunk_never_marked_done, failed_file_is_never_reported_as_success, complete_with_different_hash_after_done_is_refused | — |
| FR-11 staging, publish only when verified | Built | `.drop-staging`, `storage.rename_no_replace`, D-004 | unit: recovery_*; e2e: server_killed_during_verification_recovers | 8 |
| FR-12 names kept, never overwrite | Built | `names.py`, `transfers._place` | unit: sanitize*, publish_never_overwrites_foreign_file; e2e: same_name_different_content_numbered, hostile_and_unusual_names | — |
| FR-13 mtime kept, contents untouched | Built + Owner | `os.utime` in `_place`; bytes never transformed | e2e: video_sized_upload_and_mtime_kept, byte_identical | 15 |
| FR-14 free-space check | Built | `transfers.create` (507, counts other unfinished uploads), destination check before cross-drive publish, ENOSPC handling | unit: free_space_check, free_space_counts_other_unfinished_uploads; e2e: disk_nearly_full_refused_up_front, disk_fills_during_upload_fails_cleanly | — |
| FR-15 notifications batch/failure | Built + Owner | `notify.py`; failure, disk-full refusal and expiry notices in `transfers.py` | e2e: notifications_batch_and_failure (batch + failure), disk_nearly_full_refused_up_front, partial_upload_expires | 0 |
| FR-16 start on login, restart on crash | Built + Owner | `scripts/install` launchd plist (KeepAlive) | Manual install round trip with a test label (launchd restarted it after `kill -9`; see progress.md) | 13 |
| FR-17 configurable destination, external drive fallback/hold | Built + Owner | `config.py`, `_publish` hold/fallback, `_drive_watch` | e2e: destination_drive_unavailable_fallback, …_hold_then_publish, drive_unplugged_mid_upload | 17 |
| FR-18 day folders, duplicates skipped | Built | `_place`, `delivered` index | e2e: same_file_shared_twice, early_duplicate_hint | 16 |
| FR-19 menu-bar icon (Could) | **Built as an on-demand Mac app** (D-016, D-026) | `mac/`, `scripts/install` | unit: cli_json_status_pair_and_config, set_config_value_*, notification_goes_through_app_*, test_service.py (setup, uninstall, D-029); scripts/test builds Drop.app | Owner |

## Security and access
| Req | Status | Where | Tests | Owner |
|---|---|---|---|---|
| FR-20 pairing only | Built + Owner | `auth.py`, `cli.py pair`, `api.device` | unit: pairing_*; e2e: requires_pairing, wrong_pair_code_and_burn, pair_code_single_use | 18 |
| FR-21 tailnet only | Built + Owner | loopback bind enforced (`config.load_config`), `tailscale serve` in install, doctor fails on Funnel | unit: config_refuses_public_bind, serve_summary_detects_publish_and_funnel; e2e: binds_loopback_only | doctor in SETUP |
| FR-22 keep Mac awake | Built + Owner | `power.py` caffeinate `-i -w` | e2e: caffeinate_held_during_transfer_and_released | 12 |
| NFR-12 encrypted | Built | Tailscale (WireGuard) + HTTPS via serve; no cloud | e2e: https_self_signed_smoke | — |
| NFR-13 name cleaning | Built | `names.sanitize_name` | unit: sanitize; e2e: hostile_and_unusual_names | — |
| NFR-14 secrets | Built | hashed tokens/codes, log redaction | e2e: token_never_logged | — |

## Reliability, speed, ease
| Req | Status | Evidence |
|---|---|---|
| NFR-1 no silent loss | Built | every path ends in an end state; SW records before redirect; needs re-share instead of forgetting |
| NFR-2 no corruption | Built | per-chunk + whole-file SHA-256; e2e corrupted_chunk_* |
| NFR-3 interruption-safe | Built + Owner | e2e network/kill tests; br reload/offline/kill; owner 6–13 |
| NFR-4 idempotent | Built | e2e duplicate_chunk_*, complete_is_idempotent; unit create_is_idempotent |
| NFR-5 crash-safe both sides | Built | unit recovery_*; br reload_mid_upload |
| NFR-6 source never changed | Built | the phone only reads `File`/OPFS copies |
| NFR-7 sent as-is | Built | raw `application/octet-stream` chunks |
| NFR-8 flat memory | Built | e2e file_over_4gb_flat_memory (server 86 MB); br memory_flat_with_large_file |
| NFR-9 streaming hashes | Built | hash-wasm streaming on phone (`js/hasher.js`); server hashes while writing |
| NFR-10 tunable, defaults from bench | Built | `config.chunk_size/parallel` → `/status`; docs/benchmarks |
| NFR-11 speed + route shown | Built + Owner | `js/format.js SpeedMeter`, route pill, slow-route banner; owner 14 |
| NFR-15 light on the Mac | Built | ~76 MB on disk, idle 34 MB RSS |
| NFR-16 one-command install/start/stop, README | Built | `scripts/install`, `start`, `stop`; SETUP.md |
| NFR-17 structured logs + health | Built | `logsetup.py` JSON lines with rotation; `GET /api/v1/health` |
| NFR-18 automated fault tests | Built | `tests/e2e/test_faults.py`, `tests/browser` |
| Speed target ≥ 70% | Built (emulated) + Owner | default 70–79% at 20 MB/s, ~98% at 4 MB/s (emulated); real path is owner step 14 |
