# Operator terminology

Use the [catalog](../src/capsule_vision/localization/catalog.py) keys below for
the same purpose in every desktop language. The first key in each row gives the
Chinese and English reference text. Additional keys in that row must have the
same wording in each locale. Preserve local grammar in complete sentences.

| Catalog keys | 简体中文 | English | Meaning in this application |
| --- | --- | --- | --- |
| `batch_id` | 批次 | Batch | Production lot. Use only for the entity when there is no label to show. |
| `batch_input` | 批号 | Batch ID | Operator-entered label. Use on the Inspect card, in forms, record columns and report scopes. Keep the internal UUID out of these fields. |
| `batch_current` | 当前批号 | Current batch ID | The currently selected label. |
| `batch` | 设置批次 | Set batch | Open the dialog to create or resume a batch. |
| `batch_select`, `batch.select` | 设置批号 | Set batch ID | Apply the selection. Selecting the same ID continues its totals. |
| `batch_end`, `batch.end` | 结束批次 | End batch | End the selection while retaining its history. |
| `export_run` | 运行 | Run | One inspection session. A batch can span multiple runs. |
| `batch_start_account` | 启动用户 | Started by | Username recorded when the run started. The reviewer may be different. |
| `batch_recent_end` | 最近活动 / 结束时间 | Last activity / End | The batch row shows the latest recorded run activity or end. A run row shows its own end time when available. |
| `short_cycles` | 检测周期 | Cycles | One inspection cycle per accepted trigger or replay step. The live counter shows completions. |
| `history_cycle` | 周期 ID | Cycle ID | Identifier of one cycle. |
| `history_group` | 组 | Group | An inspection group contains one or four cycles in grouped reporting. |
| `pilot_batches` | 检测组数 | Inspection groups | Completed groups matched to a PLC counter. |
| `channel`, `history_channel` | 通道 | Channel | One inspection lane on a camera. |
| `report_inspected` | 检测位置数 | Positions inspected | OK + NG across eligible groups. Excludes EMPTY. At zero, pass rate is unavailable. |
| `page_recipe` | 配方 | Recipe | Saved inspection settings. Editing, preparation and activation are separate steps. |
| `preview_missing_body` | 未找到可测量的胶囊 | No measurable capsule found | No suitable candidate in the inspection area. This alone cannot establish EMPTY. |
| `preview_competing_bodies` | 检测到多个候选目标 | Multiple possible capsules | Two or more regions compete for selection. The number of capsules is unknown. |
| `preview_truncated_body` | 胶囊触及检测区边缘 | Capsule touches the edge of the inspection area | Even contact with the edge prevents a reliable measurement. |
| `preview_invalid_geometry` | 胶囊轮廓无法用于测量 | Cannot measure the capsule outline | The detected region cannot provide a usable measurement. |
| `preview_ambiguous_body` | 无法判断胶囊属于上视图还是下视图 | Cannot tell whether the capsule is in the upper or lower view | The detector cannot assign the candidate to one side of the view boundary. |
| `recipe_labels` | 缺陷标签 | Defect labels | A defect (缺陷) is a finding. Multiple categories can apply to the same position. |
| `process_reject` | 剔除 | Reject | A rejection (剔除) decision can be precautionary. A protocol ACK alone cannot establish physical ejection. |
| `short_reporting` | PLC 上报 | PLC reporting | Short label for the service that sends inspection results. |
| `plc_reporting` | 向 PLC 上报检测结果 | Send inspection results to the PLC | Full accessible label for the service. |
| `plc_report_failed` | PLC 上报失败 | PLC reporting failed | Check the PLC service and its diagnostics. |
| `report_failed` | 导出失败 | Export failed | A report file could not be exported. |
| `processing` | 最近一次检测耗时 | Last inspection duration | The elapsed time shown as Δt in per-cycle operation. |
| `batch_duration` | 组耗时 | Group time | From admission of the first cycle until the last required result. Excludes subsequent PLC checks, writes and ACK. |
| `alarm_name` | 报警 | Alarm | An observed alarm signal. |
| `records_seen_active` | 读取时有报警 | Active when read | The signal was active at the time of a read. The activation time is unknown. |
| `records_seen_clear` | 读取时无报警 | Inactive when read | The signal was clear at the time of a read. The recovery time is unknown. |
| `state_FAULT` | 故障 | Fault | An application state. |
| `error` | 技术异常 | Technical error | A check can fail while a separate check confirms NG. |
| `identity_full_name` | 姓名 | Full name | The field value used in review signatures. |
| `identity_set_name` | 设置姓名 | Set full name | Open the editor for that field. |
| `batch_review_action` | 复核 | Review | Inspect the saved batch summary. |
| `batch_review_sign` | 签名确认 | Sign review | Confirm review of that summary. The signature grants no release authority. |

## Writing parameters and sending results

Keep the action, timing and scope explicit when shortening a caption.

* The parameter editor accepts an empty field or a single hyphen (`-`) to
  preserve a PLC value. Zero (`0`) is an explicit value. Selecting a saved recipe
  on **Inspect** writes the specified values and verifies them by reading them
  back. Use the localized tab name from `nav_inspect` in this instruction.
* **Values entered** counts populated parameters in the recipe editor,
  including unsaved input. Saving, applying and verifying are separate steps.
  A failed application can leave some PLC values changed. Ask the operator
  to check the current values before retrying.
* Merge setting `0` sends results per cycle. Settings `1` and `4` send one
  group of one or four cycles respectively. Reporting has its own enable switch.
  An ACK alone cannot establish readback, consumption or physical ejection.
* If [group synchronization](communication.md#plc-group-reporting) is lost,
  ask the operator to check the PLC counter and trigger timing. Retain the
  original diagnostic below the localized guidance for troubleshooting.
* EMPTY image archiving requires six confirmed empty channels on the
  same camera. UNKNOWN cannot count as an empty position. The individual
  classification gives NG precedence over ERROR.
* In four-cycle mode, the NG image option saves all four images from each
  camera with a final NG channel or an OK channel with an area exclusion.
  The short audit label names the option. Its full explanation belongs on
  the control and in its accessible description.

## Counting and review

For per-cycle operation, count each channel observation again on each inspection.
The same capsule can appear more than once. In grouped reporting, count each
channel position once within a completed group matched to the PLC counter.
Group NG includes both confirmed defects and precautionary rejects. Batch
records, review and production reports use these group totals even if the
current display has switched modes. See [accounting](architecture.md#production-history)
and [reports](architecture.md#manual-reports).

When changing a term, check every language in the [three support tiers](configuration.md#language-support).
Keep the captions and aliases in this table in sync with the catalog.
[Terminology checks](../tests/unit/test_terminology.py) run in the normal test
suite. They check exact labels, equivalent keys, distinct concepts and required
technical tokens. Review longer phrases in context with an equipment operator.
Audit descriptions may state the recorded action more precisely than a button.
