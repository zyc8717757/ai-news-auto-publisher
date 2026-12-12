import os
import subprocess
import time


def invoke(*args):
    return subprocess.run(["ai-news", "--data", ".runtime/data", "--remote", *args], check=False).returncode


def main():
    issue = os.environ["ISSUE"]
    mode = os.environ.get("RUN_MODE", "run")
    verified = mode == "send"
    if mode != "send":
        if os.environ.get("DEPLOY_OUTCOME") == "success":
            for delay in (0, 10, 20, 40):
                if delay:
                    time.sleep(delay)
                if invoke("mark-deployment", "--issue", issue) == 0:
                    verified = True
                    break
        if not verified:
            if invoke("mark-deployment", "--issue", issue, "--failed"):
                return 1
    if mode == "redeploy":
        return 0 if verified else 1
    args = ["send", "--issue", issue]
    if os.environ.get("RESEND") == "true":
        args.append("--resend")
    mail_status = invoke(*args)
    return mail_status if verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
