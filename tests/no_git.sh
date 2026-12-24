#!/usr/bin/env bash
# A folder without git, wrapped in another folder, with spaces in its path. Also project detection.
set -u
K=$(cd "$(dirname "$0")/.." && pwd -P); T=$(cd "$(mktemp -d)" && pwd -P); trap 'rm -rf "$T"' EXIT; fails=0
bad(){ echo "BAD $*"; cat "$T/o" 2>/dev/null; fails=$((fails+1)); }
y(){ d="$1"; shift; if "$@" >"$T/o" 2>&1; then echo "ok $d"; else bad "$d"; fi; }
P="$T/My project/service"; mkdir -p "$P/app" "$P/tests"; cd "$P"
echo '[project]' > pyproject.toml; touch tests/__init__.py app/__init__.py; echo SECRET=1 > .env; echo x > dump.rdb
printf 'import unittest\nclass A(unittest.TestCase):\n    def test_a(self): pass\n' > tests/test_a.py
y attach "$K/.factory/attach.sh" "$T/My project"
[ -f .factory/profile.json ] && echo "ok wrapper folder resolved" || bad wrapper
y "unittest, not pytest" grep -q "python3 -m unittest discover -s tests -t ." .factory/profile.json
F="python3 .factory/factory.py"
seen(){ echo '{"session_id":"S","tool_name":"Bash","tool_input":{"command":"python3 .factory/factory.py start x"}}' | $F hook pre; }
seen; y start $F start "Greet" --session S; D=.factory/runs/$(cat .factory/runs/ACTIVE)
git --git-dir=.factory/snapshot.git ls-tree -r HEAD --name-only | grep -qE 'env|rdb|pyc|factory|claude' && bad "snapshot leaks" || echo "ok snapshot clean"
printf -- '- AC1: x\n' > $D/requirements.md; y baseline $F checks --baseline
echo '{"tasks":[{"id":"T1","title":"t","goal":"g","files":["app/greet.py"],"done_when":"d","covers":["AC1"]}]}' > $D/plan.json
python3 - $D <<'E'
import json, sys
run = 'python3 -c "from app.greet import hi; assert hi()==1"'
json.dump({"evals": [{"id": f"E{i}", "category": c, "covers": ["AC1"], "run": run}
          for i, c in enumerate(["correctness", "edge_case", "end_to_end"])]}, open(sys.argv[1] + "/evals.json", "w"))
E
y "design approved" python3 "$K/tests/approve_design.py"; y plan $F plan-ok; y wave $F wave
hook(){ python3 -c "import json,sys;print(json.dumps(dict(session_id='S',cwd=sys.argv[3],agent_id='x',agent_type='factory-worker',tool_name=sys.argv[1],tool_input=json.loads(sys.argv[2]))))" "$1" "$2" "$PWD" |
  CLAUDE_PROJECT_DIR="$PWD" sh -c "$(python3 -c "import json;print(json.load(open('.claude/settings.json'))['hooks']['PreToolUse'][0]['hooks'][0]['command'])")"; }
[ -z "$(hook Write "{\"file_path\":\"$PWD/app/greet.py\"}")" ] && echo "ok owned write" || bad "owned write"
hook Write '{"file_path":"tests/test_a.py"}' | grep -q deny && echo "ok unowned denied" || bad "unowned write"
echo 'def hi(): return 1' > app/greet.py; echo y > dump.rdb
[ "$($F diff --names)" = app/greet.py ] && echo "ok diff" || bad diff
y done $F task-done T1; y checks $F checks; C=$(sed -n "s/^Code: //p" "$T/o"); echo "Code: $C" | tee $D/verifier/report.md > $D/judge/report.md; y verifier $F record verifier PASS; y evals $F run-evals
echo '{"code":"'$C'","requirements":[{"id":"AC1","met":true,"evidence":"e"}]}' > $D/judge/grades.json; y judge $F record judge PASS
echo m > $D/memory/report.md; y memory $F record memory; y finish $F finish; seen; y "second run" $F start two --session S
M="$T/mono"; mkdir -p "$M/services/api" "$M/web app"; cd "$M"; git init -q; touch services/api/go.mod; echo '{"scripts":{"test":"x"}}' > "web app/package.json"
y "attach monorepo" "$K/.factory/attach.sh"
y "monorepo checks" python3 -c "import json;r=[c['run'] for c in json.load(open('.factory/profile.json'))['checks']];assert 'cd services/api && go test ./...' in r and \"cd 'web app' && npm run test\" in r, r"
echo "failures: $fails"; exit $((fails > 0))
