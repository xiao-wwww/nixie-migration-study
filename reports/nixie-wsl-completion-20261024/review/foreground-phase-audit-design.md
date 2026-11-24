# Mixed 前台请求相位审计

离线入口为 `scripts/analyze_foreground_stalls.py RUN --output NEW_JSON`；只分析已结束、原始结果封存的 run，不操作GPU/daemon。输出保留原 source status、critical-path parser状态及输入hash，不将描述性结果变为应用正确性证明。

每个请求利用原始16个token时间重算TTFT、TPOT、queue及e2e；按scheduled arrival→service start、service start→first token、15个相邻token间隔、last token→done划分不相交时间段。队列时间与服务时间分开，不能把排队都归因于迁移。完整请求集/缺失请求右删失仍由critical-path结果保留，不仅展示完成者。

每段分别求以下观察区间的并集交集：A被target的Stop控制包络、A不在已观察atomic active-set中的区间、A自己的copy attempt包络、其它PID的copy attempt包络。Native没有active-set证据时输出null，不以0假装证明一直有执行权限。各列可能彼此重叠，不能相加；“不在active set”不是直接测得GPU阻塞，“copy envelope相交”也不是因果损失或设备copy activity。请求相位本身的长度则严格相加为e2e。

后台训练窗口以原first-step/hold释放和训练end事件字段界定。训练后评估、全状态hash和输出仍计入总应用完成时间，但不能计入训练步恢复；冻结worker无eval_end/hash_start边界，这两项内部拆分UNMEASURED。LLM每token的完整logits校验及Python开销也包含于当前插桩工作负载的token间隔，不解释为纯GPU decode耗时。

7项CPU反例通过：相位加总与TTFT精确重算、Native缺active-set不伪造0、重叠区间不双算、错误指标、缺token、时间回退、重复request。尚不据该分析宣布H2成立；需要与同到达轨迹、正确性/后台进展均通过的简单基线并列，并明确仅24请求/轮的尾部样本限制。
