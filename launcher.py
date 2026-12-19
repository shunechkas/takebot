import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
# эти настройки у каждого бота свои и не наследуются от главного
OWN = ("BOT_TOKEN", "OWNER_ID", "CHANNEL_ID", "CHANNEL_LINK",
       "MOD_GROUP_ID", "MOD_TOPIC_ID", "DB_PATH")
PREFIX = re.compile(r"^B(\d+)_(.+)$")


def build_configs():
    base = {k: v for k, v in os.environ.items() if not PREFIX.match(k)}
    configs = [("main", dict(base))]
    nums = sorted({int(m.group(1)) for k in os.environ if (m := PREFIX.match(k))})
    for n in nums:
        env = {k: v for k, v in base.items() if k not in OWN}
        for k, v in os.environ.items():
            m = PREFIX.match(k)
            if m and int(m.group(1)) == n:
                env[m.group(2)] = v
        env.setdefault("DB_PATH", f"/app/data/bot{n}.db")
        if "BOT_TOKEN" not in env:
            print(f"[launcher] B{n}: нет B{n}_BOT_TOKEN, пропускаю", flush=True)
            continue
        configs.append((f"b{n}", env))
    return configs


def pipe(name, proc):
    for line in proc.stdout:
        print(f"[{name}] {line.rstrip()}", flush=True)


def start(name, env):
    print(f"[launcher] запускаю {name}", flush=True)
    proc = subprocess.Popen([sys.executable, "-u", "bot.py"], cwd=HERE, env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace")
    threading.Thread(target=pipe, args=(name, proc), daemon=True).start()
    return proc


def main():
    configs = build_configs()
    procs = {name: start(name, env) for name, env in configs}
    while True:
        time.sleep(10)
        for name, env in configs:
            if procs[name].poll() is not None:
                print(f"[launcher] {name} упал (код {procs[name].returncode}), перезапуск",
                      flush=True)
                procs[name] = start(name, env)


if __name__ == "__main__":
    main()
