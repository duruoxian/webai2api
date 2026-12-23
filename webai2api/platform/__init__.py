"""平台层（P1 起逐步落地；九模块见设计书 §6.2）。

模块一览：
- ``capabilities``：``PLATFORM_CAPABILITIES`` 能力矩阵唯一源（纯数据，不 import 后端）
- ``secrets``：凭据加密（DPAPI / AES-GCM / master.key）
- ``paths``：数据目录、``app_support_dir()``/``log_dir()`` 平台落点、私密文件权限、
  internal-token 单一位置
- ``proxy``：系统代理/TUN 探测与浏览器出口参数（``EgressUnsupported`` 显式失败）
- ``browser``：浏览器后端选择与登录探测（WebKitGTK / cocoa / WebView2）
- ``procs``：子进程启停（POSIX 进程组 / Windows taskkill）
- ``logging``：轮转日志初始化（``init_logging``，无 ``is_available``）
- ``notify``：桌面通知（Windows toast / macOS osascript / Linux notify-send，降级 log_only）
- ``tray``：托盘（Windows 委托既有模块，非 Windows 明确降级）
- ``autostart``：开机自启（Windows HKCU 委托，plist/desktop 构造器已就位）
- ``single_instance``：进程内幂等的单实例锁
"""
