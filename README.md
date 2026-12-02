# 社区触读图册印房

阅览室交来册件清单，供纸方送来带逐张纸号的底纸。值班员录入批次、册型与纸位后开班。验样员量厚度和试压痕，分拣员为每册办理合格候选，压印员按原单实取及压印，交件员扫码核收。下一班可核对旧班实物的纸批、实际纸号、实取序号与原验收。

## 本地运行

使用 Python 3.11，依赖仅标准库。服务只监听环回地址。

```sh
python3 -B -m workbench.http --data-dir data --port 8765
python3 -B check_project.py
python3 -B -m workbench.http --demo
```

`check_project.py` 由物化平台提供。在纯源码副本可用 `python3 -B -m unittest discover -s tests -t . -v` 运行同一套测试。演示从 `samples/workday.json` 发出真实 HTTP 请求，用 `samples/expected.json` 的逐项预期比对结果，数据库放在临时目录。启动只初始化缺失表。值班和机器数据分别保存在 `desk.sqlite3` 与 `machine.sqlite3`，重复启动保留已有资料。

## 请求协议

POST 使用 JSON 对象。字段名如下表，除标明可选外均须提供。纸号按纸批定位，班号、册号及各类原单号分别在各自作用域内唯一。标识使用非空可打印字符串，路径中的标识需按 URL 路径段编码。错误响应为 `{"error":"代码","message":"原因"}`。非法参数通常为 400，原号异参为 409，查不到已登记身份为 404。派纸待核、缺纸、机器待核和扫码拒收属于正常业务响应，HTTP 状态为 200。未知机器操作查询返回 404。

| 用途 | 方法与路径 | 参数 |
| --- | --- | --- |
| 录入 | `POST /inputs` | `batch`，`specifications` 数组的 `booklet_type,min_um,max_um`，`sheets` 数组的 `sheet,position,imprint_ok`，`booklets` 数组的 `booklet,booklet_type` |
| I1 开班 | `POST /shifts` | `shift,batch` |
| I2 验样 | `POST /samples` | `batch,sheet,booklet_type,thickness_um,mark_ok` |
| I3 派纸 | `POST /dispatch` | `shift,booklet,request,candidates` |
| I3 查单 | `GET /dispatch/{request}` | 原请求号 |
| I4 取纸压印 | `POST /press` | `shift,request,operation` |
| I5 查机器 | `GET /press/{operation}` | 机器操作号 |
| I5 核回 | `POST /press/reconcile` | `operation`，把机器已有实取证据入值班库 |
| 机器流水 | `GET /machine/takes?batch=P` | 批号，按实取序号列出实际取纸 |
| I6 验收 | `POST /deliveries` | `booklet,sheet,operation,imprint_id` |
| I6 查验收 | `GET /deliveries/{booklet}` | 册号 |
| I7 封班 | `POST /seals` | `shift,seal` |
| I7 复领 | `GET /seals/{seal}` 或 `GET /archive/{booklet}` | 封班号或封班件册号 |
| I8 岗位清单 | `GET /shifts/{shift}/queues/{role}` | `sampling`、`dispatch`、`press` 或 `handover`。前两种可加 `?booklet_type=tactile` 查看按册型计算的资格 |

### 验样与派纸

录入可以用空数组保留已有类别，逐张纸位在批内唯一，重复载入按同参复用。纸位为非负整数，越小越先被机器选取。`imprint_ok` 是模拟压印时在该纸位观察到的质量，独立于验样的 `mark_ok`。册型规格及实测厚度使用非负整数微米，范围含两端，测量和规格不作舍入。`mark_ok` 必须是布尔值。每张底纸保留一份原始实测，其他册型读取同一实测按自己的规格复核。验样原号由批号和纸号构成，原登记的册型和实测同参才能复用。

候选必须是非空纸号数组，按去重后的集合比较同参。未知、错批、未验样或不合格候选报输入错误，合法但没有履约办法的候选报 `unavailable`。每册有一个有效原派纸单。原单部分结局可兑现时为 `pending`，无首执，查实后可原号续办。每种结局都有共同兑现办法时为 `accepted`。首执固定记录原册和原候选，实纸查实后查单状态变为 `taken`，首执照旧。

### 取纸、交件与封班

每批至多保留一笔已授权且尚未核回实取的操作。等待前笔核回的已受理原单可登记操作号并报告 `pending`。每个获准纸号都保证其余承诺尚有完整的兑现办法。一次失答的结果包括尚未实取，或从本次已授权纸号中恰取一张。匹配见证可随结局不同，交件只认机器实取。机器记录原操作身份、唯一实纸和序号，随后记录该次压印的 `pass` 或 `fail`。查询 I5 不取纸，也不改变分拣状态。已实取未压印的结果为 `taken`，已登记压印为 `imprinted`。I4 原号同参可续办或领回同一实取。失答时可通过 I5 复核，或经 I4 同号重投取回并核回。

验收要求分拣已核回实际纸、扫描纸号一致且机器原执属于该册该次合格压印。拒收保留 `reason`，补扫成功后生成固定验收号。同参重复验收复领，已验收册换参冲突。封班把当时正式验收件按册号排序写成独立快照。同封班号同参复领，已封班另用封班号返回冲突。封班后仍可查询未入册的待办状态，也可完成其办理，旧班册保持封存时的内容。交件清单以正式验收为完成依据，同时标明已封存的册件。

正常回归覆盖端点及无效测量、两种册型、重开与改参、固定纸号、实取前扣留、实取后及回包前中断、待核时的两纸和三纸共同履约、未知操作只读查询、错纸和错凭据、压印质量、岗位视图、封班和隔班复领。
