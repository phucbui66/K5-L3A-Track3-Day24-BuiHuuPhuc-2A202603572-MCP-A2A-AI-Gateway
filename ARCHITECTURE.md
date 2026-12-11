# Architecture Record · Day 24 · Track 3

Cập nhật tài liệu này cùng source; mục tiêu là mô tả quyết định có thể kiểm chứng, không ghi prompt bí mật hoặc chain-of-thought.

## 1. System overview

Vẽ hoặc mô tả luồng từ `inputs/<case_id>.json` đến MCP calls, specialist agents, verifier, output và trace. Có thể bắt đầu từ sơ đồ trong [README](README.md#kiến-trúc-hệ-thống) rồi sửa theo thiết kế của bạn.

```text
Input → Coordinator → Specialists → Verifier → Output
                         │              │
                         └── MCP ───────┴── Trace
```

## 2. Agent ownership

| Actor | Input | Trách nhiệm | Output/handoff |
| --- | --- | --- | --- |
| Coordinator | case input, case_id, referenced order | Chọn specialist, giữ correlation theo case_id, ghép kết quả | Quyết định issue và chuyển bản nháp cho verifier |
| Order/item | order_id từ input | Gọi `get_order`, `get_order_items`; không suy diễn từ customer_message | order, items và entity ids |
| Payment | order_id | Gọi `get_payments`, phân biệt duplicate authorization, overcharge và split payment | payment totals và handoff |
| Shipment | order_id | Gọi `get_shipment`, so ngày giao và thời điểm bàn giao với hạn item | delivery classification |
| Refund | order_id | Gọi `get_refunds`, chỉ phân loại pending/failed khi evidence có trạng thái | refund status |
| Policy | issue/topic | Gọi `get_policy`; khi hai nguồn lệch thì gọi thêm `data_sources` | policy decision và conflict resolution |
| Verifier | output nháp, refs trong case | Kiểm schema, entity scope, totals, action/status và ownership của refs | PASS hoặc hạ cấp `insufficient_evidence` |

Nêu rõ actor nào được quyền gọi tool nào. Tránh cho mọi agent quyền truy vấn tất cả tool nếu không cần thiết.

## 3. Giao tiếp giữa các agent

Mô tả dữ liệu mà coordinator giao cho từng agent và nhận lại (message envelope), correlation theo `case_id`, điều kiện handoff, timeout và cách tránh vòng lặp. Chỉ trace sự kiện/decision code quan sát được; không trace nội dung suy luận riêng.

## 4. Evidence lifecycle

Mô tả cách validate MCP response, lưu `evidence_ref`, map evidence vào claim/output và emit `tool_result_consumed`. Evidence không được tái sử dụng giữa các case.

## 5. Failure policy

| Failure | Retry? | Fallback | Trace event/code |
| --- | --- | --- | --- |
| MCP timeout / 5xx / 429 | Có: tối đa 3 lần, exponential backoff + jitter, `call_timeout` 60s (`resilience.py`) | Hết lần retry thì `GatewayError(transient)`, case ra `insufficient_evidence` (`fallback.py`) | `verification_completed`, `FALLBACK_TOOL_TRANSIENT` |
| Not found | Không: cache âm theo idempotency key | `try_call` để agent hạ cấp kết luận, hoặc fallback của CLI | `FALLBACK_TOOL_NOT_FOUND` |
| Response sai evidence contract | Không | Fallback, không dùng dữ liệu đó | `FALLBACK_TOOL_INVALID_RESPONSE` |
| LLM lỗi / timeout / JSON hỏng | Failover qua provider kế tiếp, circuit breaker (`llm_gateway.py`) | Rule fallback bắt buộc | Không trace prompt; ghi `provider` vào attributes nếu cần |
| Source conflict | Không retry; gọi `get_policy(data_sources)` | Chọn nguồn được policy ưu tiên, ghi `data_conflicts` | `RESOLVE_SOURCE_CONFLICT` |
| Invalid specialist result | Không dùng dữ liệu lỗi | Gateway/CLI đưa case về fallback, không tự sửa evidence | `FALLBACK_TOOL_INVALID_RESPONSE` |

Kiểm thử offline: `day24 simulate` và `pytest` (xem `docs/resilience.md`).

Retry phải có giới hạn và idempotent. Không chuyển missing evidence thành dữ liệu phỏng đoán.

## 6. Verification invariants

Liệt kê kiểm tra trước finalize: schema, entity scope, evidence ownership, claim linkage, money totals, responsibility/action consistency và confidence bounds.

Trong implementation, verifier kiểm tra các invariant này bằng cách chỉ đưa vào output các
`evidence_ref` vừa nhận trong cùng case; tổng `refund_lines` bằng
`recommended_refund_brl`; output có refund thì phải có action `ISSUE_REFUND`; output không
đủ dữ liệu dùng confidence thấp và không có refund. Các specialist đều handoff về
coordinator, sau đó coordinator emit một `verification_completed`.

## 7. Reproducibility

Ghi model/config, dependency pinning, concurrency limit, random seed (nếu có), lệnh chạy và các giới hạn tài nguyên. Không ghi API key.
