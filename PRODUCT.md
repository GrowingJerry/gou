# 测试管理平台

## Platform

web

## Stack

Vue 3、Vue Router、Pinia、Element Plus，服务端使用 Django 和 DRF。依赖和视觉资源随本地包发布。

## Users

测试人员从本人任务进入项目，执行测试、提交结果、填写工作记录。项目负责人检查节点和风险，分配任务。复核人依据可见的提交独立核验。主管的查看范围和代办权限分别判断。

## Product Purpose

让团队沿项目、阶段、任务、执行和记录找到风险的原始证据，并能从当前工作位置继续办理。

## Positioning

面向实际交付的中文测试工具，演示与日常工作共用正式界面。

## Operating Context

以桌面长时间使用为主，窄屏也能查看项目和办理任务。需要支持内网部署，外部系统和模型可能未配置。

## Capabilities and Constraints

以接口返回的可见集合为准。任务完成、阶段进度、运行通过率与记录工时分别统计。项目切换不能保留其他项目的明细。禁止将本地规则检查标成模型结果，禁止用样例填充真实空态。

## Brand Commitments

保留 TESTHUB 粒子登录和浅色门户。业务页面优先可读、可操作，科技感体现在可辨认的材质、结构和反馈。

## Evidence on Hand

平台路由与模块目录见 frontend/src/views/platform/catalog.js。工作台和项目管理的显示口径见 ProjectWorkbench.vue、pm/assigned.js、pm/runtime.js 及其测试。视觉约定见 DESIGN.md。

## Product Principles

先呈现最需要处理的工作，汇总可回到来源。所有写入由用户明确触发。保留权限、状态、范围和失败原因。

## Accessibility & Inclusion

键盘可到达主操作，状态包含文字。遵循减少动态效果设置，图形失效时仍可查看读数并操作。
