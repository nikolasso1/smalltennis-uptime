#!/usr/bin/env bash
set -euo pipefail

label=uptime-open
healthy=verified:fresh:fresh
state_format='^(verified|unverified):(fresh|warning|critical|invalid|unverified):(fresh|warning|critical|invalid|unverified)$'
[[ "$STATE" == "vantage_blocked" ]] ||
[[ "$STATE" =~ $state_format ]] || { echo "Невалидный статус внешней пробы"; exit 1; }

# If the issue store is unavailable, fail rather than treating it as empty
# and sending a duplicate notification every quarter-hour.
issue_state=$(gh issue list --repo "$REPO" --label "$label" --state open --json number,body --limit 2)
issue_count=$(jq -er 'length' <<<"$issue_state")
(( issue_count < 2 )) || { echo "Обнаружено несколько активных записей монитора"; exit 1; }
issue=$(jq -r '.[0].number // empty' <<<"$issue_state")
current=$(jq -r '.[0].body // empty' <<<"$issue_state")
tag="<!-- uptime-state:$STATE -->"
details=$(printf '%s\n\n%s\n' "$tag" "$DETAILS")
changed=0

if [[ "$STATE" == "$healthy" ]]; then
  if [[ -n "$issue" ]]; then
    gh issue close "$issue" --repo "$REPO" --comment "Прямая внешняя проверка и свежесть обоих фидов подтверждены."
    changed=1
  fi
elif [[ -z "$issue" ]]; then
  gh issue create --repo "$REPO" --label "$label" --title "smalltennis.ru: отклонение внешнего монитора" --body "$details"
  changed=1
elif ! grep -Fxq -- "$tag" <<<"$current"; then
  gh issue edit "$issue" --repo "$REPO" --body "$details"
  changed=1
fi

if [[ "$FORCE_ALERT" == "true" || "$changed" == "1" ]]; then
  if [[ -z "${TG_TOKEN:-}" || -z "${TG_CHAT:-}" ]]; then
    echo "Канал уведомлений не задан"
    [[ "$FORCE_ALERT" != "true" ]]
    exit
  fi
  message="$DETAILS"
  if [[ "$FORCE_ALERT" == "true" ]]; then
    message="Тест внешнего монитора smalltennis.ru."
  fi
  # The Telegram URL contains a secret. Do not let curl or its body echo it.
  result=$(curl -q --silent --fail --max-time 12 \
    "https://api.telegram.org/bot${TG_TOKEN}/sendMessage" \
    --data-urlencode "chat_id=${TG_CHAT}" --data-urlencode "text=${message}") ||
    { echo "Не удалось доставить уведомление"; exit 1; }
  jq -e '.ok == true' <<<"$result" >/dev/null
fi
