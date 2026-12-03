# Agent 选择 Sumo 操作

先识别用户需要的物理量和真实文件，再选固定工具。材料、自旋或图形组合不需要另写适配器。后端或格式不确定时调用 `sumo.capabilities`；它区分 adapter 可用、已安装 API 可用和外部验证证据，不能替代输入检查。

当用户需要源数据表或不需要图形的 DOS/PDOS、bands、采样路径带边、d-band center 时，使用独立的 `electronic_structure` 命令；表格输出可按需交给 `data_export.export_electronic`。这些命令读取 VASP 原生 DOSCAR/EIGENVAL/PROCAR 页并使用自身零点/选择定义，不调用 Sumo 上游，也不替代这里的绘图操作。

合并 VASP 能带、DOS 或公共 SCF 零点时，比较 XML 顶层生成器报告的版本。已知版本不同触发 `CALCULATION_INVALID`，类型化操作报告 `electronic_vasp_version_incompatible`。组合输入的版本证据缺失、畸形或内部冲突时，结果带告警，类型化操作将 `vasp_version` 列入兼容性的 `unknown`。

| 用户意图 / 数据 | 工具与关键参数 |
|---|---|
| 现有 VASP 五图、SCF 公共 Fermi 参考、旧 CSV 契约 | `sumo.plot`，`band_path/dos_path/scf_path` 与五图子集 |
| band、RGB/stacked 投影、多个 split 文件、选 spin、band + DOS | `sumo.bandplot`；`filenames`、`kpoints_files`、`projection_selection`、`mode`、`spin`、`dos_file` |
| TDOS / 元素、轨道、lm、元素内原子索引 / spin / subplot | `sumo.dosplot`；`elements`、`lm_orbitals`、`atoms`、`spin`、`subplot` |
| 声子色散、force-derived DOS 或已算好的 YAML / JSON overlay | `sumo.phonon_bandplot`；`dim`、`qmesh`、`dos_mode`、`born`、`from_json` |
| 吸收、loss、实/虚介电常数或折射率 | `sumo.optplot`；六种 `modes`、`average`、`units`、gap markers、逐 mode 轴限 |
| 带边和有效质量拟合 | `sumo.bandstats`；sample points、简并容差、`parabolic` |
| 生成新的 band/phonon k 路径文件 | `sumo.kgen`；结构、path method、自定义分支、density、split / IBZKPT |

工具声明是唯一参数来源。按后端输入选择 VASP / CASTEP / Questaal；每条路径都是注册 workspace 内的相对文件，配套文件也逐个经 Registry 守卫和快照。不要从 README 示例推断当前用户的真实目录、Fermi 值、spin 或计算已经收敛。

## 参考能量和组合

`sumo.plot` 保持原公共 SCF 参考契约：XML Fermi 与 OUTCAR 对照；本地既有 GaAs 值为 2.3218867307 eV，其他输入必须从自己的证据读取。新 `bandplot` 缺省/null `zero_energy` 采用上游 band VBM（绝缘体）或 Fermi（金属），并将实际数值应用到同一 DOS 面板。`dosplot` 缺省用上游 DOS reader 调整后的参考；`shift=false` 且没有显式零点时保持绝对能量；显式 `zero_energy` 优先并关闭冲突的默认 shift。实际模式、数值、公式在 `resolved_parameters.energy_zero` 与图数据中记录。

band + DOS、多段 bands 和 bandstats 在快照上核对结构、关键 Hamiltonian、spin、电子收敛与参考。已知冲突拒绝；缺失的 Hamiltonian/收敛证据列为 unknown 并告警。多段 band 的 Fermi 跨度还受 0.05 eV 门槛限制。多记录电子兼容性逐对检查所有已知结构、spin 和 Hamiltonian 值；缺失值保留为 unknown，不能遮住后续已知冲突或非传递容差链。数值 Hamiltonian 容差为绝对 1e-8、零相对容差；晶格为 1e-4 Å，周期分数坐标为 1e-4。这是 Sumo 输入门禁，不证明潜势执行身份或能量排名。不要把这个同一体系门禁用于多材料 optics 或 phonon overlay。

## 有界结构化映射

- 元素/轨道选择用 `elements=["Sn:s,p", "I:p"]`，原子用元素内零起点索引 `atoms=["I:0,1"]`。`I:*` 按真实结构展开为该元素所有索引并保留元素过滤；空分段、重复项和重复颜色键拒绝。
- `projection_selection=["Sn:s", "I:p"]` 的 RGB 最多三通道；stacked 接受更多选择。RGBA、线型、散点大小和通道保存在图数据中。坐标/属性回读不证明投影权重归一化或科学含义；上游 stacked spin TODO 有独立警告。
- 光学 `band_gap_values=[1.25,null]` 提供真正数字数组。`band_gaps=["1.25",null,"auto","other/vasprun.xml.gz"]` 是安全混合映射，长度需匹配输入；单独 `[]` / `["auto"]` 读取可用输入 VASP gaps。外部 XML 同样经 Registry/hash/快照后提取数值。两种 gap 字段不能同时提供；省略/null 不画 marker。
- `ymin/ymax` 是共用数字/null；`ymin_series/ymax_series` 用每 mode 的数字字符串、null 或 `auto`，显式覆盖共用值。数量必须匹配 modes；上下界有限且有序。
- 矩阵是三项对角或九项扁平数组；自定义路径 `kpt_list="0 0 0, 0.5 0 0 | 0.5 0 0, 0.5 0.5 0"`，标签使用对应分支和逗号。样式/字体为 allowlist。
- `image_formats=["png","pdf","svg"]` 输出多个格式；省略时使用 `image_format`。现有目录禁止复用；输出路径、prefix、plt 都由服务管理。

## 上游限制与证据

Questaal band+DOS、多文件 Questaal bands、非 VASP 投影 bands、Questaal kgen split、CASTEP band+DOS scissor 和 `bandstats.temperature` 对应上游未支持的路径，明确拒绝。CASTEP phonon kgen 可用；其他 code 的 phonon kgen 拒绝。`make_folders=false` 固定，不复制计算文件。

Questaal init kgen 使用 `QuestaalInit.from_file(preprocessor=False)` 加上游 path/writer 的固定等价适配，永不根据 PATH 启动 rdfile；需要预处理的语法明确 unsupported。CASTEP band+DOS 使用同一组上游 reader/plotter，正确配对 DOS 自身 companions 并保留 atoms/total_only。Phonopy 4.10 computed DOS 只适配 public mesh/total-DOS 方法；没有修改安装包或另写物理算法。

`sumo.validate` 重读每操作必要产物：图容器、科学 artist 坐标/属性、电子源序列和实际参考；有效质量样本/带边；生成 k 点坐标与数量。参考线、空文件或 `numeric_readback=true` 文本不能满足要求。验证不作真实性认证，也不重新运行原始计算。

`verified`、`numeric_readback`、`scientific_status=not_assessed`、`visual_reviewed` 分别报告。图默认为 `visual_reviewed=false`；无图统计/kgen 为 null。查看实际图片再记录视觉判断。已接受真实数据/宿主范围和本轮 developer fixtures 的差别只以 [P0_STATUS](P0_STATUS.md) 为准；旧 wheel 和旧阶段 3 记录不覆盖新代码。

原始 VASP 文件只读。不要读取 POTCAR 正文、WAVECAR、CHG/CHGCAR 或 LOCPOT；不要提交 HPC/VASP、安装依赖、修改用户配置/profile 或重启活跃宿主来完成普通绘图。

## v2 回读与声子单位

源到图线和图线到源都需覆盖。图线几何匹配将实际物理 axis、panel role 和 observable 纳入匹配键；source row 与实际 artist 必须在这三项上相符，不能用另一 subplot 或 band/DOS/phonon 类型的同值几何补足覆盖。只有同 axis、同 panel role、同 observable 且坐标、样式和 marker 面积相同的几何可以合法重合并共享可见 artist；这种重合仍不能区分同一面板中的独立物理通道。请求窗口外的 bands/points，以及实际 marker 尺寸全部为零的散点，可在按实际坐标、窗口和尺寸验证后不显示；不能仅凭已保存的 applicability/status 声明豁免。丢失不同 spin/投影/分支会使 numeric_readback 失败。声子必须保留规范 source_data，self-reported label/observable 或唯一参考线不能充当源证据。

Phonopy YAML 频率按 THz 格式约定读取；旧无单位标记的 Pymatgen JSON 同样按 THz，明确记录这个约定。wrapper 先转换 YAML/JSON 到目标 units，上游已经转换的 force/CASTEP 不再转换。新 JSON 的 dftw_frequency_unit 保持导入/导出自洽；声子 web JSON 遵循 cm-1 约定。读 resolved_parameters.frequency_unit_conversions 核对输入/输出单位和比例。

对普通能带线，重复的高对称点可以形成单点分支。只有该点与同面板、同自旋、同能带、同线样式的多点分支端点精确重合时，回读才接受它为 `duplicate_band_endpoint`。

yscale 是 DOS 轴限的正除数，密度数组不随它缩放。Questaal density 标为 upstream/native normalization unverified：上游只把能量 Ry 转 eV，Jacobian / 归一化尚未独立科学证明；保留数值，不擅自归一化。
