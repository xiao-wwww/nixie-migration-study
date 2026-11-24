服务器 checkpoint1 接续

来源为此前封存阶段读取的项目聊天 [服务器checkpoint1](chatgpt-conversation://6adb90c7-d2c8-83ee-a070-eeef49787c85) 用户粘贴记录。本轮只复核此前摘要，没有建立服务器连接，也没有新增服务器实验。

RTX5090 的 Native+MPS 小探针中，两类kernel各六条，设备活动区间重叠并集82447876ns、任一kernel活动并集82450084ns，约99.9973%。此比例仅适用于该探针区间，不代表整段程序或SM利用率。原始nsys文件、探针源码及PID/correlation映射仍未取得；MPS+Nixie未验证。WSL的新正确性结果不能据此升级为设备并发或MPS兼容证据。

原摘要与聊天导出位于上一阶段server-checkpoint1目录；其封存收据复制为previous-phase-seal.json，原文件路径和摘要SHA256见origins.json。