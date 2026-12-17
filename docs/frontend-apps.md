# 实验工作台前端协作

同一实验使用同一个工作台，入口为 `/projects/{project_id}/`。打开实验后，侧栏按需加载子应用。当前共用一个仓库和静态文件服务，三个子应用可以分别修改，发布仍随平台一起进行。

| 维护范围 | telemetry_monitor/static 下的文件 | 直接打开 |
| --- | --- | --- |
| 仿真智能体 | apps/simulation/index.js | ?tab=simulation |
| 反馈智能体 | apps/feedback/index.js | ?tab=feedback&evaluation_id=记录ID |
| 公共数据查询 | apps/data/index.js | ?tab=data |
| 侧栏、应用注册和生命周期 | portal.js | 所有页面 |
| 原有生成器、评估器与实验状态 | dashboard.js、index.html | ?tab=generator 或 ?tab=evaluator |

## 子应用约定

使用浏览器原生 ES 模块。工作台从本地 vendor 加载 single-spa 6.0.3 的 mountRootParcel，无需 CDN 或前端构建。新模块在 portal.js 的 apps 数组登记键名、标题和图标路径，创建 apps/键名/index.js。各模块导出 async mount(props) 和 async unmount(props)。

- domElement 是当前模块的容器。仅在这里查询和更新节点。容器使用 Shadow DOM，复用 style.css 和主题变量。局部样式留在各自目录。
- projectId 来自实验路径。evaluationId 指向评估记录，可以为空。仿真轮次 run_id、设备会话 session_id 和评估记录 id 各有用途，不可混用。
- read("/api/evaluations") 自动补上实验前缀，返回 JSON。离开页面时 signal 中止请求。卸载时自行清除订阅、定时器和外部监听。保留旧生成器和评估器的运行状态，子应用随切换重建。
- navigate("evaluator", id) 打开对应评估。selectEvaluation(id) 更新当前记录和地址，刷新后可恢复。跨模块通过这些接口传递上下文。
- 仿真模块可调用 applyPlan({sensors, duration}) 填入设备列表和秒数。生成器检查运行状态，用户确认后才启动。当前为手动编排，尚未接入自动生成方案的模型。
- 反馈模块导出 project_id 和 evaluation 摘要。当前数据可用于查看误报和漏检，未包含连续检测分数、逐点遥测和完整事件真值。未接入自动生成规则或下发配置的服务。

## 数据接口

读接口均以 /projects/{project_id} 为前缀，使用 GET。后端由 projects.py 选择实验实例，再由 server.py 和 experiments.py 读取数据。前端模块在同一页面执行，样式隔离不承担权限控制。只加载受信任的模块。

| 相对路径 | 用途 |
| --- | --- |
| /api/devices | 设备键名和显示信息 |
| /api/agent | 现有仿真运行状态、检测器和当前轮次 |
| /api/trials | 最近 50 轮仿真，使用 evaluation_id 关联评估 |
| /api/evaluations | 分页结果，支持 limit、offset。navigation=true 时返回 current，current_id 指定记录 |
| /api/evaluations/{id} | 单条评估摘要，跨实验或记录不存在时返回 404 |

新增数据时先约定字段、单位、缺失值和记录关联方式，再扩展后端及 apps/data 的查询项，最后由使用方接入。避免直接依赖另一子应用的 DOM 或数据库表。

## 本地联调

在仓库根目录执行以下命令，用临时目录隔离本次实验数据。

```sh
uv run --frozen python run_system.py --port 18763 --esa-port 18764 --run-dir "$(mktemp -d)"
```

1. 打开 http://127.0.0.1:18763/ ，使用内置检测器新建实验 A 和 B。
2. 在 A 的仿真智能体选择陀螺仪和 5 秒，填入生成器。确认参数后开始，切换页面再返回，检查同一轮运行完成。
3. 在反馈智能体选择记录，刷新后核对地址中的 evaluation_id。查看评估并在数据接口查询选中记录，核对两边的检测器版本和指标。
4. 将同一个反馈链接的项目 ID 换为 B。应提示记录不存在或不属于该实验，不展示 A 的摘要。
5. 折叠侧栏并使用浏览器前进、后退，检查页面和选中记录。完成后用 Ctrl+C 停止本地服务。
