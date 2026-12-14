# 单元测试执行报告 (`u_report`)

> **module**: global ｜ **type**: unit_report ｜ **run_id**: <run_id> ｜ **updated_at**: YYYY-MM-DD ｜ **status**: <passed|failed|error>

## 1. 执行概览

- **执行命令**：`<unit_runner_command>`
- **退出码（Exit Code）**：`<exit_code>`
- **执行时间**：`<executed_at>`（总耗时：`<duration_ms> ms`）

| 总用例数 | 通过 (Passed) | 失败 (Failed) | 跳过 (Skipped) | 通过率 | 行覆盖率 | 分支覆盖率 |
|---|---|---|---|---|---|---|
| <total> | <passed> | <failed> | <skipped> | <pass_rate> | N/A | N/A |

<coverage_note>

## 2. 模块与用例执行明细

| 用例 ID | 所属模块 | 场景类型 | 绑定测试函数 | 状态 | 耗时 (ms) |
|---|---|---|---|---|---|
| `UT-<module>-001` | `<module>` | `<scenario>` | `<test_func_and_parameter_id>` | <PASS/FAIL/SKIP> | <duration_ms> |

- **执行范围**：<应测与实际发现的用例编号数、参数化实例数、通过率分母>
- **未验证项**：<按编号说明跳过、未收集或中断的原因及剩余风险>

## 3. 失败与异常诊断

<status_based_diagnosis>

## 4. 未覆盖符号

<coverage_section>
