# 松弛末态如何交接给静态单点

## 选对两个目录

确认源计算是目标松弛，目标计算是预期静态单点。先对照作业和归档身份，再用 `vasp.check_stage_handoff` 读取源 CONTCAR 与目标 POSCAR 的长度和 SHA-256。调度器成功只说明执行状态，还需核对松弛末步和静态电子收敛。

## 只差换行符时怎么写

如果原始字节摘要不同，换行规范化后相同，可以记录换行线索，仍保留字节冲突。需要确认几何时，用 `vasp.read_structure` 分别检查有效晶格、元素、同序坐标和选择性动力学标记。像移、缩放、原子重排、坐标基底和实际元素标签均要解释。不能把格式差异诊断直接当作几何核验通过。

## 检查阶段设置

区分停止离子更新等预期改变和泛函、势、自旋、约束等需要解释的差异。保留缺失、未收敛和冲突的具体位置。源 CONTCAR 为空、末步证据缺失或交接对象不清时，暂停使用后续单点作排名，先查明实际输入来源。

For a CONTCAR to POSCAR stage handoff, retain the byte hashes. A successful scheduler state cannot prove that relaxation converged.

依据见 [VASP CONTCAR](https://vasp.at/wiki/index.php/CONTCAR) 和 [POSCAR](https://vasp.at/wiki/index.php/POSCAR)。
