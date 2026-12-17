# openvps-service-check

أداة بتتأكد إن كل خدماتك شغالة قبل ما تنشر أو قبل ما تعمل أي حاجة: بتقرا ملف JSON صغير فيه الخدمات وإزاي تتأكد من كل واحدة، ومين بيعتمد على مين، وبتفحص بالترتيب. لو خدمة وقعت، بتقولك مين اتأثر بيها بدل ما تفضل تدور. بايثون 3 بدون مكتبات.

Checks that your services are actually up, in dependency order, before a deploy or a restart. You describe each service in a small JSON file: how to check it, and what depends on what. When something is down, it tells you which services are affected instead of leaving you to guess. Pure Python 3, no dependencies.

## التثبيت / Install

```bash
git clone https://github.com/OpenVPS/openvps-service-check.git
cd openvps-service-check
```

## الاستخدام / Usage

```bash
python3 service_check.py --config services.json
python3 service_check.py --config services.json --json
python3 service_check.py --config services.json --timeout 1
```

## ملف الخدمات / The services file

```json
{
  "services": [
    {"name": "network", "check": {"type": "command", "command": "ip route | grep -q default"}},
    {"name": "postgres", "check": {"type": "port", "host": "127.0.0.1", "port": 5432}, "depends_on": ["network"]},
    {"name": "redis", "check": {"type": "port", "host": "127.0.0.1", "port": 6379}, "depends_on": ["network"]},
    {"name": "api", "check": {"type": "http", "url": "http://127.0.0.1:8000/health"}, "depends_on": ["postgres", "redis"]},
    {"name": "worker", "check": {"type": "unit", "unit": "openvps-worker"}, "depends_on": ["redis"]},
    {"name": "backup", "check": {"type": "unit", "unit": "openvps-backup"}, "required": false}
  ]
}
```

## أنواع الفحص / Check types

| النوع / Type | الحقول / Fields | بيتأكد من / Checks |
| --- | --- | --- |
| `port` | `host`، `port` | إن البورت مفتوح ومستقبل اتصال / the TCP port accepts a connection |
| `http` | `url`، و`expect_status` اختياري | إن الطلب رجع، والكود أقل من 400 أو الكود المتوقع / the URL answers, with a status under 400 or the expected code |
| `command` | `command` | إن الأمر خرج بكود 0 / the command exits 0 |
| `unit` | `unit` | إن الـ systemd unit شغالة (`systemctl is-active`) |

`depends_on` بيحدد الترتيب. اللي بيعتمد على خدمة واقعة بيتعلّم `SKIP` بدل ما يتفحص. و`required: false` بيخلي الخدمة اختيارية: لو وقعت بتظهر كـ DOWN بس مش بتفشّل الأمر.

`depends_on` sets the order. Anything depending on a service that is down is marked `SKIP` instead of being checked. `required: false` marks a service optional: it still shows as DOWN but does not fail the run.

## مخرجات مثال / Example output

```text
network              UP    command exited 0
postgres             DOWN  port 127.0.0.1:5432 failed: Connection refused
                           affects api
redis                UP    port 127.0.0.1:6379 is open
api                  SKIP  depends on postgres
worker               UP    command exited 0

summary: 3 up, 1 down, 1 skipped, timeout 3.0s
FAILED: postgres
```

## أكواد الخروج / Exit codes

- `0`: كل الخدمات المطلوبة شغالة / every required service is up.
- `1`: خدمة مطلوبة واقعة / a required service is down.
- `2`: ملف الإعداد غلط (JSON بايظ، دورة في الاعتماد، خدمة مش معروفة) / bad config: invalid JSON, a dependency cycle, or an unknown service.

## قبل النشر / Before a deploy

```bash
python3 service_check.py --config services.json || { echo "services down, deploy cancelled"; exit 1; }
```

بيشتغل من cron أو من سكريبت النشر، و`--json` بيطلع نفس النتيجة لماكينة، و`--timeout` بيحدد أقصى انتظار لكل فحص.

It works from cron or a deploy script; `--json` gives the same result to a machine, and `--timeout` caps how long each check may take.

## الترخيص / License

MIT
