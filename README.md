# smalltennis-uptime

Независимый внешний сторож production `https://smalltennis.ru`.

Зачем: с 09.12.2026 Timeweb фильтрует наши адреса (дом, VPN, VPS), поэтому проверка
доступности не может жить на нашей инфраструктуре. Здесь она живёт на раннерах GitHub.

- `.github/workflows/monitor.yml` — проба каждые 15 минут: `/`, `/deploy-version.txt`,
  `/feeds/picklematch.php`, `/novosti/`. Запросы прямые, с `Cache-Control: no-cache`
  и одноразовым `?nc=<ts>`, без прокси-кешей.
- Сбой → открытый issue с меткой `uptime-open` + сообщение в Telegram.
- Восстановление → issue закрывается + сообщение в Telegram.
- Пока всё зелёное, сообщений нет: сторож молчит.
- Ручная проверка канала: Actions → monitor → Run workflow → `force_alert`.

Секреты (TG_BOT_TOKEN, TG_CHAT_ID) хранятся только в Settings → Secrets, в код не попадают.
