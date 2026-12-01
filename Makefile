# 开发文档 6.2 约定 make dev / test / eval / up
# 当前已实现：install / dev / dev-web / test / ask / ask-stream / ingest / clean

PY    := .venv/bin/python
VENV  := .venv
Q     ?= 刻蚀机真空度异常怎么排查？
HOST  ?= 127.0.0.1
PORT  ?= 8000

.PHONY: venv install install-web test ask ask-stream ingest dev dev-web clean keys pack verify import-pkg rollback accept-m1 accept-m2 accept-m3 sync ack flush-receipts

## venv: 创建虚拟环境
venv:
	python3 -m venv $(VENV)

## install: 建虚拟环境并安装锁定版本依赖
install: venv
	$(PY) -m pip install --upgrade pip
	$(PY) -m pip install -r requirements.txt

## install-web: 安装前端依赖（Vue3 + Vite）
install-web:
	cd frontend && npm install

## ingest: 一键入库（解析 -> 切片 -> 向量化），--rebuild 先清空索引
ingest:
	$(PY) scripts/ingest.py --rebuild

## dev: 启动后端 API（默认 http://127.0.0.1:8000 ，文档 /docs）
dev:
	$(PY) -m uvicorn backend.main:app --reload --host $(HOST) --port $(PORT)

## dev-web: 启动前端开发服务器（默认 http://127.0.0.1:5173，代理 /api 与 /static 到 8000）
dev-web:
	cd frontend && npm run dev

## test: 跑全部测试（RAG + 链路 + 校验）
test:
	$(PY) -m pytest tests/ -q

## ask: 命令行单问，例如 make ask Q="参数下限是多少"
ask:
	$(PY) scripts/ask.py "$(Q)"

## ask-stream: 走流式链路
ask-stream:
	$(PY) scripts/ask.py "$(Q)" --stream

## clean: 清理字节码与测试缓存
clean:
	find . -name __pycache__ -type d -not -path "./$(VENV)/*" -exec rm -rf {} +
	rm -rf .pytest_cache

## keys: 生成知识包签名密钥（打包机执行一次）
keys:
	$(PY) scripts/gen_keys.py

## pack: 打包并签名，例如 make pack VERSION=2026.11.1
pack:
	$(PY) scripts/pack.py --version $(VERSION)

## verify: 校验知识包，例如 make verify PKG=dist/packages/pkg-xxx.zip
verify:
	$(PY) scripts/verify_package.py $(PKG)

## import-pkg: 导入并激活知识包
import-pkg:
	$(PY) scripts/import_package.py $(PKG) --activate

## rollback: 回滚到指定版本（版本号或包 ID）
rollback:
	$(PY) scripts/rollback.py $(VERSION)

## accept-m1: 知识包交付链路验收（M1）
accept-m1:
	$(PY) scripts/acceptance_m1.py

## accept-m2: M2 验收（矩阵/灰度/通告/同步）
accept-m2:
	$(PY) scripts/acceptance_m2.py

## sync: 从发布源同步知识包，例如 make sync SOURCE=D:/release/smka
sync:
	$(PY) scripts/sync_package.py --source $(SOURCE)

## ack: 确认安全通告，例如 make ack OPERATOR=alice
ack:
	$(PY) scripts/ack_notice.py --operator $(OPERATOR)

## accept-m3: 回执闭环 / 卸载 / 比例灰度验收
accept-m3:
	$(PY) scripts/acceptance_m3.py

## flush-receipts: 重试投递回执
flush-receipts:
	$(PY) scripts/flush_receipts.py
