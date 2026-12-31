# toy-service

供 AI-SDLC 流水线修改和验证的 FastAPI 任务靶仓库。基线提供内存型任务 CRUD 与 notes，`GET /tasks` 返回普通数组，**不预装分页**；分页是流水线需要生成的演示改动。

## 运行

从仓库根使用 pipeline 虚拟环境启动：

```bash
ai-sdlc-pipeline/.venv/bin/python -m uvicorn toy_service.api:create_app \
  --factory --app-dir toy-service/src --port 8000
```

打开 http://127.0.0.1:8000。页面支持创建任务、生成 12 条演示数据、刷新、空态和错误态。

页面兼容两种 API 形状：

- 数组响应：明确显示“API 尚未提供分页元信息”，页大小和翻页按钮禁用。
- `{items, meta}` 分页 envelope：自动启用页大小、上一页/下一页、页码与总数。

因此页面本身无需随分页 PR 改写；合并或检出后端分页改动并重启服务后即可看到控制区启用。数据仅在进程内存中保存，重启后清空。

## 验证

```bash
cd toy-service
python -m pip install -e ".[dev]"
python -m unittest discover -s tests -p "test_*.py"
```

流水线核心回归测试使用 `ai-sdlc-pipeline/tests/fixtures/toy-service` 的独立无分页副本，不复制这个可变的演示 checkout，避免分页 PR 反向污染测试基线。
