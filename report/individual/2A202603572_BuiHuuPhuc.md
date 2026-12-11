# Báo cáo Day 24 · Track 3 · Bùi Hữu Phúc · 2A202603572

Fork: repository local của học viên

## 0. Dự đoán

Commit dự đoán: workflow_sha `2533ddc04ceb`.

| Điều kiện | Dự đoán retries | Dự đoán fallback_cases | Vì sao |
|---|---:|---:|---|
| `fault=0` | 0 | 0 | Không tiêm lỗi |
| `fault=0.05` | khoảng 20 | 0 | Retry xử lý phần lớn lỗi transient |
| `fault=0.2` | khoảng 120 | 3 | Một số chuỗi lỗi vượt quá 3 lần thử |

Dự đoán phù hợp với cơ chế retry tối đa 3 lần và fallback thành insufficient evidence khi gateway không thể cung cấp bằng chứng.

## 1. Thí nghiệm độ bền

| note | workflow_sha | requests | server_calls | retries | failures | fallback_cases |
|---|---|---:|---:|---:|---:|---:|
| `fault=0` | `2533ddc04ceb` | 561 | 561 | 0 | 0 | 0 |
| `fault=0.05` | `2533ddc04ceb` | 561 | 581 | 20 | 0 | 0 |
| `fault=0.2` | `2533ddc04ceb` | 555 | 677 | 122 | 3 | 3 |
| `final` | `2533ddc04ceb` | 561 | 561 | 0 | 0 | 0 |

Retry che lỗi đến mức fault 0.05 trong lần thử này; ở fault 0.2 vẫn có 3 case vượt quá retry budget. `server_calls` lớn hơn `requests` vì mỗi lỗi transient tạo thêm các lần gọi retry: tăng 20 lần ở fault 0.05 và 122 lần ở fault 0.2. Các case fallback ở fault 0.2 được trả về `insufficient_evidence`, confidence thấp, không đoán dữ liệu bị thiếu.

## 2. Naive so với resilient

| scenario | naive | resilient calls | retries | fallback |
|---|---|---:|---:|---|
| happy_path | OK | 4 | 0 | - |
| transient_timeout | CRASH | 3 | 1 | - |
| server_503_twice | CRASH | 4 | 2 | - |
| hung_call | OK | 3 | 1 | - |
| full_outage | CRASH | 4 | 2 | insufficient_evidence |
| not_found | CRASH | 1 | 0 | insufficient_evidence |
| bad_response | CRASH | 2 | 0 | insufficient_evidence |
| duplicate_calls | OK | 2 | 0 | dedup |
| llm_primary_down | CRASH | 1 | 0 | secondary |
| llm_bad_json | CRASH | 1 | 0 | secondary |
| llm_all_down | CRASH | 1 | 0 | rule_fallback |

ResilientGateway dùng retry có giới hạn, timeout, phân loại lỗi và cache/idempotency; nhờ vậy lỗi transient không làm dừng toàn bộ workflow, còn outage hoặc evidence không hợp lệ không bị biến thành phán đoán bịa.

## 3. Phân tích 3 case

### 3.1 Một case insufficient_evidence

`L3A_MOCK_007` có `primary_issue=insufficient_evidence`, confidence `0.2` và chỉ có `1` evidence_ref. Agent không có đủ order reference để kiểm tra; kết luận là chưa đủ bằng chứng, không đề xuất refund.

### 3.2 Một case có data_conflicts

`L3A_MOCK_021` được phân loại `late_delivery_logistics`, confidence `0.72`, có `7` evidence_refs và `1` data conflict. Workflow gọi order, item, shipment và policy agents; policy `data_sources` quyết định nguồn được ưu tiên, đồng thời ghi field, sources, selected_source và resolution_code thay vì âm thầm chọn một giá trị.

### 3.3 Một case chưa chắc chắn

`L3A_MOCK_006` ở thí nghiệm `fault=0.2` bị fallback sau `3` attempt cho tool `get_shipment`. Vì shipment evidence không truy cập được, kết luận bị hạ xuống `insufficient_evidence`; cách sửa là chạy lại với gateway ổn định hoặc thu thập lại shipment evidence, không suy đoán trạng thái giao hàng.

## 4. Giới hạn

| Phần mô phỏng | Hệ quả cho kết luận |
|---|---|
| Dữ liệu theo cấu trúc Olist, có tình huống tiêm thêm | Kết quả phản ánh schema và case mô phỏng, không đại diện mọi sàn thương mại điện tử. |
| Lời khiếu nại sinh từ mẫu câu | Khả năng hiểu ngôn ngữ tự nhiên ngoài các mẫu này chưa được chứng minh. |
| Gateway chạy local, lỗi tiêm ngẫu nhiên theo `--fault-rate` | Metrics thay đổi giữa các lần chạy; cần nhìn cả retries và fallback. |
| Chấm bằng scorer so với đáp án có sẵn | Đúng theo contract/scorer không đồng nghĩa production-ready. |

## 5. Ghi nhận hỗ trợ

AI đã hỗ trợ đọc README, GUIDE, RULES, RUBRIC, CHECKPOINTS, SUBMISSION và ARCHITECTURE; hỗ trợ rà soát workflow, chạy pytest, mock gateway, các thí nghiệm fault injection, package và verify. Các quyết định về evidence provenance, retry, fallback và data conflict được kiểm tra lại bằng test và output thực tế.

## 6. Bonus

Không thực hiện bonus MCP Apps/AG-UI.
