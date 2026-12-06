# 地下水位制图：最小搜索半径服务

同一观测次、最多 300 口井：给定误差上限，选出**最小**搜索半径，使每口井都能
由半径内（含边界）的**异井群**井按距离平方倒数加权平均得到预测值，且每口井的
绝对误差均不超过上限。返回各井预测值和实际用到的井号。

## 结论模型

对半径 `r`，井 `i` 只用 `group_code` 不同、欧氏距离 `d(i,j) <= r` 的井：

```
pred_i(r) = Σ_j level_j / d_ij²  /  Σ_j 1 / d_ij²
```

合格条件：每口井至少有一个异群邻居，且 `|pred_i(r) - level_i| <= max_abs_error_m`。

**为什么返回的半径是严格最小值，而不是某个整数档位**：相邻两个互不相同的井间
距离之间，邻居集合不变，预测值和误差也不变；可行性只可能在半径跨过某个井间距
离时改变。半径 0 无邻居必然不合格，所以若存在可行半径，最小值必定是某个井间距
离。服务按距离升序逐个检验边界，第一个合格的边界即为精确最小半径，复杂度
`O(n² log n)`（最多 300 口井，最坏约 0.25 秒）。

边界包含：半径恰好等于井间距时该井计入。浮点尾数噪声内的等距被合并为一个边界，
对外报告的半径取该边界最大值（最多相差几个 ulp），不会把数学上同一边界拆成两个。
每个候选边界都会用 `math.fsum` 独立重算一遍，避免增量求和误差造成"假可行"；
增量判定落入舍入噪声时，以独立重算为准。

## 一次查询只认一份已生效底稿

- 每次成功写入（首次装载或更正批次）生成一个**只增不改**的新修订，整份井表快照
  入库。查询开始时读一次当前修订号，之后只读该修订的数据，因此并发更正不会让
  一次查询混用两份底稿。
- **更正批次是原子的**：批内任一井号不存在、批内重复井号、更正后井号或坐标重复，
  整批拒绝，不产生新修订，原底稿与查询结果保持不变。
- **受理失败照原底稿出数**：HTTP 422 返回结构化错误（`unknown_well_code` /
  `duplicate_well_code` / `overlapping_coordinates` 等），当前修订与查询结果不变。
- **更正后无合格半径报无解**：返回 `status: "no_solution"`、`radius_m: null`、空
  `wells`，并在 `diagnostics` 中给出原因（`no_other_group_wells` /
  `no_feasible_radius`）、无邻居井号、以及即使半径无穷大仍超限的井及其实测/预测值。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查 |
| POST | `/drafts` | 装载底稿（1–300 口井），返回新修订号 |
| GET | `/drafts/current` | 当前生效修订、井数、井群数 |
| GET | `/drafts/current/wells` | 当前生效底稿的井表 |
| POST | `/drafts/corrections` | 成批更正井群/坐标/水位（部分字段），返回新修订号 |
| GET | `/revisions` | 修订审计列表 |
| GET | `/revisions/{revision}/wells` | 指定历史修订的井表 |
| POST | `/radius/query` | 给定误差上限，核定最小半径 |

- 坐标与水位必须是有限数值；坐标系为米制投影坐标，服务不负责投影转换。
- 井号与井群编号非空、最长 128 字符；同一底稿中井号唯一、**米制坐标互不重合**。
- 数值边界：坐标 `[-1e8, 1e8]` 米，水位 `[-1e6, 1e6]` 米，误差上限 `[0, 1e6]` 米。
- 请求体禁止未声明字段（`extra: forbid`），严格类型（布尔、字符串不会被当作数字）。

### 核定半径的调用示例

```bash
# 1) 装载底稿（examples/wells.json，15 口井、3 个井群）
curl -s -X POST http://localhost:8000/drafts \
  -H 'content-type: application/json' \
  --data-binary @examples/wells.json
# => {"revision":1,"well_count":15,"group_count":3}

# 2) 误差上限 0.75 m：核定最小半径
curl -s -X POST http://localhost:8000/radius/query \
  -H 'content-type: application/json' \
  -d '{"max_abs_error_m":0.75}'
```

返回（节选，`wells` 按井号排序，`neighbor_well_codes` 即实际用到的井）：

```json
{
  "revision": 1,
  "status": "solved",
  "max_abs_error_m": 0.75,
  "radius_m": 117.72125763854211,
  "well_count": 15,
  "wells": [
    {
      "well_code": "东片-01",
      "group_code": "东片",
      "level_m": 46.006,
      "predicted_level_m": 45.642,
      "abs_error_m": 0.364,
      "neighbor_well_codes": ["南片-05"]
    }
  ],
  "diagnostics": null
}
```

半径 `117.72125763854211 m` 恰好是 `东片-01` 与 `南片-05` 的井间距离：再小就
没有邻居，井间距离升序中它是第一个让全部 15 口井都合格的边界。同一底稿把上限
收紧到 0.35 m 则无解（超出上限的是 `南片-02`，最远半径仍差 0.464 m）。

```bash
# 3) 成批更正两口井（部分字段），生成修订 2
curl -s -X POST http://localhost:8000/drafts/corrections \
  -H 'content-type: application/json' \
  -d '{"corrections":[
        {"well_code":"南片-02","level_m":100.0},
        {"well_code":"北片-04","x_m":1290.0,"y_m":2150.0}]}'
# => {"revision":2,"well_count":15,"corrected_well_codes":["北片-04","南片-02"]}

# 4) 更正后同一上限已无合格半径，报无解（附诊断）
curl -s -X POST http://localhost:8000/radius/query \
  -H 'content-type: application/json' -d '{"max_abs_error_m":0.75}'
# => status "no_solution", radius_m null, diagnostics.reason "no_feasible_radius"

# 5) 受理失败（井号不存在）：整批拒绝，底稿仍是修订 2
curl -s -X POST http://localhost:8000/drafts/corrections \
  -H 'content-type: application/json' \
  -d '{"corrections":[{"well_code":"不存在","level_m":1.0}]}'
# => HTTP 422 {"error":{"code":"unknown_well_code",...}}
curl -s http://localhost:8000/drafts/current
# => {"revision":2,...}
```

`python3 examples/demo.py http://localhost:8000` 会依次跑完上述场景并逐井打印
预测值和用到的井号。交互式文档在 `/docs`。

## Docker Compose 启动

```bash
docker compose up --build -d
curl -s http://localhost:8000/healthz          # {"status":"ok"}
docker compose logs -f gw-radius
docker compose down                            # 加 -v 才会删除 SQLite 卷
```

SQLite 文件位于卷 `gw-data` 的 `/data/gw_radius.sqlite3`（可用 `GW_RADIUS_DB`
覆盖）。镜像以非 root 用户运行。注意：单容器内 Uvicorn 单进程 + SQLite WAL，
适合一个水文组的内部工具；若要多副本横向扩，需要换成共享数据库，SQLite 不适合。

## 本地测试

```bash
python3 -m pip install -r requirements-dev.txt
python3 -m pytest -q
```

测试覆盖：精确最小半径与暴力枚举参照的随机对拍（25 组 × 4 个上限 + 随机抽样）、
边界包含、无解诊断、300 口井满载、坐标重叠与批量原子拒绝、修订不可变、并发查询
不混用底稿（3 读 1 写线程）等。

## 已知边界与待完成

- 半径核定按井间距全量扫描，最坏 `O(n² log n)`；300 口井实测约 0.2–0.3 秒，
  若上限放宽到数千口井需要空间索引（如 KD 树）与分块扫描，当前未做。
- 服务不做坐标投影/单位转换，输入必须已是米制投影坐标。
- 单副本部署；未做鉴权、限流、备份策略与 Prometheus 指标。
- 当前开发机没有 Docker，容器文件已按最小镜像写好但未在本机实际 `docker
  compose up` 验证（详见交付说明）；应用层已用真实 Uvicorn 进程跑过完整示例。
