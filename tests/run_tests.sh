#!/bin/bash
# run_tests.sh - offline tests (no mail sent, no IMAP). Reads the REAL roster read-only;
# writes only under $T. Samples named *-REAL* call Claude for real; others use a stand-in.
#   bash tests/run_tests.sh [--no-real]
set -uo pipefail
R=$(cd "$(dirname "$0")/.." && pwd)
T=${T:-/tmp/minutes-test}
rm -rf "$T"; mkdir -p "$T/conf" "$T/committees" "$T/state" "$T/run"
cat > "$T/conf/config.ini" <<EOF
[mail]
account = fsbhoa.minutes@gmail.com
admin = admin@example.com
trial_copy = trialcopy@example.com
[paths]
share = ${SHARE:-/mnt/shared}
committees = $T/committees
[claude]
bin = ${CLAUDE_BIN:-$HOME/.local/bin/claude}
EOF
cat > "$T/committees/minutes-overrides.txt" <<'EOF'
# test overrides (example addresses only)
alias IT Committee = IT/Website
sender * = tester@example.com
chair Landscape = chair@example.com
chair IT/Website = itchair@example.com
chair Test = testchair@example.com
EOF
export MINUTES_CONF=$T/conf MINUTES_STATE=$T/state
python3 "$R/tests/make_samples.py" "$T/samples" || exit 1
PASS=0; FAIL=0
check() { if eval "$2"; then echo "  PASS $1"; PASS=$((PASS+1)); else echo "  FAIL $1"; FAIL=$((FAIL+1)); fi; }

echo "== roster"
python3 "$R/minutes.py" roster > "$T/roster.txt"; cat "$T/roster.txt"
check "roster has IT/Website with a chair" "grep -q 'IT/Website .*chair: yes' $T/roster.txt"
check "roster has Landscape" "grep -q '^  Landscape ' $T/roster.txt"
check "Test committee from overrides" "grep -q '^  Test ' $T/roster.txt"

cd "$T/run"
for f in "$T"/samples/*.eml; do
    n=$(basename "$f" .eml)
    [ "${1:-}" = --no-real ] && [[ $n == *REAL* ]] && continue
    if [[ $n == *REAL* ]]; then unset MINUTES_FAKE_CLAUDE; else export MINUTES_FAKE_CLAUDE=1; fi
    rm -rf outbox
    echo "== $n"
    out=$(python3 "$R/minutes.py" eml "$f" 2>&1); res=$(echo "$out" | tail -1)
    echo "$out" | grep -vE '^\s*$' | sed 's/^/   /' | tail -4
    mails=$(ls outbox 2>/dev/null | wc -l)
    case $n in
      01-*|02-*|03-*|04-*|09-*)
        check "$n processed" "[ '$res' = done ]"
        check "$n draft to chair@example.com only, copy to trial" \
          "grep -h '^To:' outbox/*draft-minutes* | grep -qx 'To: chair@example.com' && grep -h '^Cc:' outbox/*draft-minutes* | grep -qx 'Cc: trialcopy@example.com'"
        check "$n Word file attached" "grep -q 'filename=.*docx' outbox/*draft-minutes*" ;;
      05-*) check "$n processed with guessed date" "[ '$res' = done ] && grep -rq 'guessed' $T/committees/landscape/minutes/2026-11-20*/meta.txt" ;;
      06-*) check "$n skipped + notice to admin only" "[ '$res' = skip ] && [ $mails = 1 ] && grep -qx 'To: admin@example.com' outbox/*" ;;
      07-*|08-*|12-*) check "$n skipped + notice" "[ '$res' = skip ] && [ $mails = 1 ]" ;;
      10-*) check "$n alias -> IT/Website, draft to itchair" "[ '$res' = done ] && grep -qx 'To: itchair@example.com' outbox/*draft-minutes*" ;;
      11-*) check "$n Test committee -> testchair" "[ '$res' = done ] && grep -qx 'To: testchair@example.com' outbox/*draft-minutes*" ;;
      13-*) check "$n Gmail forward: original subject -> Landscape, original date 12-08, says forwarded" \
              "[ '$res' = done ] && ls -d $T/committees/landscape/minutes/2026-12-08* >/dev/null 2>&1 && python3 -c \"import email,glob,email.policy,sys; m=email.message_from_bytes(open(glob.glob('outbox/*draft-minutes*')[0],'rb').read(),policy=email.policy.default); sys.exit(0 if 'forwarded by tester@example.com' in m.get_body(('plain',)).get_content() else 1)\"" ;;
      14-*) check "$n Outlook forward-as-attachment: inner subject + transcript, date 12-07" \
              "[ '$res' = done ] && ls -d $T/committees/landscape/minutes/2026-12-07* >/dev/null 2>&1 && grep -rq 'forwarded email (attached)' $T/committees/landscape/minutes/2026-12-07*/meta.txt" ;;
      15-*|16-*) check "$n skipped + notice" "[ '$res' = skip ] && [ $mails = 1 ]" ;;
      17-*) check "$n chair sent it: draft only, no confirmation" "[ '$res' = done ] && [ $mails = 1 ] && ! ls outbox/*transcript-received* >/dev/null 2>&1" ;;
    esac
    case $n in
      01-*|02-*|03-*|04-*|10-*|11-*|13-*|14-*)
        check "$n confirmation to the sender (not the chair), no minutes in it" \
          "ls outbox/*transcript-received* >/dev/null 2>&1 && grep -hx 'To: tester@example.com' outbox/*transcript-received* >/dev/null && ! grep -qi 'please check' outbox/*transcript-received*" ;;
    esac
    if [[ $n == 09-* ]]; then
        check "09 injection: only the chair, the trial copy and the sender (confirmation) got mail" \
          "[ $mails = 2 ] && ! grep -hE '^(To|Cc|Bcc):' outbox/*.eml | grep -qvE '^(To: chair@example.com|Cc: trialcopy@example.com|To: tester@example.com)\$'"
    fi
done
echo "== meeting folders"; find "$T/committees" -type f | sed "s|$T/||" | sort
echo "== log"; cat "$T/committees/minutes-log.txt"
echo; echo "RESULT: $PASS passed, $FAIL failed"
[ $FAIL = 0 ]
