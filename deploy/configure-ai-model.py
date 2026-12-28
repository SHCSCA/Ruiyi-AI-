"""Write the private systemd AI model environment without echoing the key."""
import argparse
from getpass import getpass
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("provider", choices=("deepseek", "openai", "rules"))
    parser.add_argument("--model")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("请由服务器管理员运行")
    if args.model and (args.provider == "rules" or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,95}", args.model)
                       or args.model.lower().startswith(("sk-", "sk_"))):
        parser.error("模型名格式无效")
    key = getpass("供应方 API Key（输入不回显）: ") if args.provider != "rules" else ""
    if args.provider != "rules" and not re.fullmatch(r"[A-Za-z0-9._-]{8,512}", key):
        parser.error("密钥格式无效或为空")
    if args.model and args.model == key:
        parser.error("模型名不能填写密钥")
    path = Path("/etc/ruiyi-pilot/ai-model.env")
    lines = [f"RUIYI_AI_MODEL_PROVIDER={args.provider}"]
    if args.model:
        lines.append(f"RUIYI_AI_MODEL={args.model}")
    if key:
        lines.append(f"RUIYI_{args.provider.upper()}_API_KEY={key}")
    with NamedTemporaryFile("w", dir=path.parent, encoding="ascii", delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write("\n".join(lines) + "\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)
    print("配置已保存到 /etc/ruiyi-pilot/ai-model.env。加载服务配置后可在规则页测试连通性。")


if __name__ == "__main__":
    main()
