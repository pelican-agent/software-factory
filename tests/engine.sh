#!/usr/bin/env bash
# Drives the engine and hooks through a whole run in a throwaway git repo, agents played by this script.
set -u
K=$(cd "$(dirname "$0")/.." && pwd -P); T=$(cd "$(mktemp -d)" && pwd -P); X=$(cd "$(mktemp -d)" && pwd -P)
trap 'rm -rf "$T" "$X"' EXIT
cd "$T"; fails=0; bad(){ echo "BAD $*"; fails=$((fails+1)); }
git init -q; git config user.email a@b; git config user.name t
mkdir src; echo 'export const add=(a,b)=>a+b;' > src/add.mjs
echo '{"name":"toy","type":"module","scripts":{"test":"node --check src/add.mjs"}}' > package.json
git add -A; git commit -qm init
$K/.factory/attach.sh $T >/dev/null || bad attach; cp .claude/settings.json $X/s1; cp CLAUDE.md $X/c1
$K/.factory/attach.sh $T >/dev/null; cmp .claude/settings.json $X/s1 && cmp CLAUDE.md $X/c1 && echo "ok reinstall idempotent"
F="python3 .factory/factory.py"
yes_(){ d="$1"; shift; if "$@" >$X/o 2>&1; then echo "ok $d"; else echo "BAD $d"; cat $X/o; fails=$((fails+1)); fi; }
no_(){ d="$1"; shift; if "$@" >$X/o 2>&1; then echo "BAD (allowed) $d"; cat $X/o; fails=$((fails+1)); else echo "ok refused: $d :: $(head -c 110 $X/o | tr '\n' ' ')"; fi; }
hook(){ # want who tool json
 python3 - "$@" <<'P' > $X/in
import json,sys
_,want,who,tool,inp=sys.argv
d=dict(session_id="S",cwd=".",hook_event_name="PreToolUse",tool_name=tool,tool_input=json.loads(inp))
if who!="main": d.update(agent_id="x",agent_type=who)
print(json.dumps(d))
P
 out=$($F hook pre < $X/in); got=allow; case "$out" in *deny*) got=deny;; esac
 if [ $got = $1 ]; then echo "ok $1 $2 $3 $(echo $4|head -c 80)"; else echo "BAD want $1: $2 $3 $4 $out"; fails=$((fails+1)); fi; }
hook allow main Bash '{"command":"git commit -m x"}'
no_ "start without hooks watching" $F start "Sub" --session S
seen(){ echo '{"session_id":"S","cwd":".","tool_name":"Bash","tool_input":{"command":"python3 .factory/factory.py start x"}}' | $F hook pre; }
echo x>junk; seen; no_ "dirty start" $F start "Sub" --session S; rm junk
seen; yes_ start $F start "Add sub" --session S; R=$(cat .factory/runs/ACTIVE); D=.factory/runs/$R
no_ "second start" $F start "x"
printf '# x\n- AC1: sub works\n- AC2: rejects strings\n' > $D/requirements.md; $F next
yes_ baseline $F checks --baseline; $F next
cat > $D/evals.json <<J
{"evals":[{"id":"E1","category":"correctness","covers":["AC1"],"run":"node {RUN}/evals/e1.mjs"},{"id":"E2","category":"edge_case","covers":["AC2"],"run":"node {RUN}/evals/e2.mjs"}]}
J
echo 'import {sub} from "../../../../src/sub.mjs"; if(sub(3,1)!==2)process.exit(1)' > $D/evals/e1.mjs
echo 'import {sub} from "../../../../src/sub.mjs"; try{sub("a",1)}catch{process.exit(0)} process.exit(1)' > $D/evals/e2.mjs
echo '{"tasks":[{"id":"T1","title":"sub","goal":"g","files":["src/sub.mjs"],"done_when":"d","covers":["AC1","AC2"]},{"id":"T2","title":"doc","goal":"g","files":["docs/**"],"done_when":"d"},{"id":"T3","title":"after","goal":"g","files":["src/*.mjs"],"done_when":"d"}]}' > $D/plan.json
no_ "plan before the design is approved" $F plan-ok; yes_ "design approved" python3 $K/tests/approve_design.py
no_ "missing e2e category" $F plan-ok
python3 - $D <<'P'
import json,sys
p=sys.argv[1]+"/evals.json";d=json.load(open(p));d["evals"]+=[{"id":"E3","category":"end_to_end","covers":["AC1"],"run":"true"},{"id":"E4","category":"correctness","type":"rubric","covers":["AC1"],"question":"clean?"}];json.dump(d,open(p,"w"))
P
yes_ plan-ok $F plan-ok; $F wave
grep -q '"T3"' <(python3 -c "import json;print([k for k in json.load(open('$D/state.json'))['tasks']])") && bad T3 || echo "ok overlapping T3 deferred"
W=factory-worker
hook allow $W Write '{"file_path":"src/sub.mjs"}'; hook deny $W Write '{"file_path":"src/add.mjs"}'; hook allow $W Edit '{"file_path":"docs/a/b.md"}'
hook deny $W Read "{\"file_path\":\"$D/evals/e1.mjs\"}"; hook deny $W Read "{\"file_path\":\"$D/evals.json\"}"; hook allow $W Read "{\"file_path\":\"$D/plan.json\"}"
hook deny $W Bash "{\"command\":\"cat $D/evals/e1.mjs\"}"; hook deny $W Grep '{"pattern":"x","path":".factory"}'; hook allow $W Grep '{"pattern":"x"}'; hook deny $W Bash '{"command":"python3 .factory/factory.py run-evals"}'
hook deny $W Write '{"file_path":"../../etc/x"}'; hook deny main Write '{"file_path":"src/sub.mjs"}'; hook allow main Write "{\"file_path\":\"$PWD/$D/requirements.md\"}"
hook deny main Write "{\"file_path\":\"$D/state.json\"}"; hook deny factory-verifier Write '{"file_path":"src/sub.mjs"}'; hook allow factory-verifier Write "{\"file_path\":\"$D/verifier/report.md\"}"
hook allow factory-memory Edit '{"file_path":"CLAUDE.md"}'; hook deny $W Edit '{"file_path":"CLAUDE.md"}'; hook deny general-purpose Write '{"file_path":"src/sub.mjs"}'; hook deny $W Edit '{"file_path":".claude/settings.json"}'
for c in 'git commit -am x' 'git -C . push' 'cd x && git add .' '/usr/bin/git stash' 'bash -c \"git commit -m y\"' 'git checkout -- .' 'git reset --hard' 'git -c user.name=x commit' 'git branch new' 'npm publish' 'npm version patch' 'gh pr create' 'kubectl apply -f x' 'mvn -B deploy' 'echo x > .claude/settings.json' 'rm -rf .factory/factory.py' 'git worktree add x'; do hook deny $W Bash "{\"command\":\"$c\"}"; done
for c in 'git status' 'git diff HEAD --stat' 'git log --oneline -5' 'git branch --show-current' 'git stash list' 'npm test' 'npm run build 2>&1 | tail' 'gh pr view 3' 'kubectl get pods' 'mvn -B verify' 'cat .gitignore' 'ls .github' 'git --no-pager diff' 'npm --version'; do hook allow $W Bash "{\"command\":\"$c\"}"; done
hook deny main mcp__jira-alerts-mcp__jsm_acknowledge_alert '{}'; hook allow main mcp__jira-alerts-mcp__jsm_get_alert '{}'; hook allow main mcp__Atlassian_Rovo__getJiraIssue '{}'; hook deny main mcp__Atlassian_Rovo__addCommentToJiraIssue '{}'; hook deny main mcp__x__update_list '{}'
hook deny main Bash '{"command":"python3 .factory/factory.py record judge PASS"}'; hook allow factory-judge Bash '{"command":"python3 .factory/factory.py record judge PASS"}'; hook deny $W Bash '{"command":"python3 .factory/factory.py finish"}'
echo '{"session_id":"OTHER","tool_name":"Bash","tool_input":{"command":"git commit"}}' | $F hook pre | grep -q deny && bad other session || echo "ok other session untouched"
echo '{"session_id":"S","background_tasks":[]}' | $F hook stop | grep -q block && echo "ok stop blocked" || bad stop
echo '{"session_id":"S","background_tasks":[{"status":"running"}]}' | $F hook stop | grep -q block && bad bg || echo "ok stop allowed while agents run"
echo 'export const sub=(a,b)=>a-b;' > src/sub.mjs
$F task-done T1 T2; $F wave; $F task-done T3
no_ "judge before verifier" $F record judge PASS
code(){ $F checks | sed -n "s/^Code: //p"; }
echo r > $D/verifier/report.md; no_ "report about no particular code" $F record verifier PASS
echo "Code: $(code)" > $X/r; python3 - $D <<'P'
import json,sys
p=sys.argv[1]+"/state.json";d=json.load(open(p));d["checks"]=None;json.dump(d,open(p,"w"))
P
cp $X/r $D/verifier/report.md; no_ "verifier pass without checks" $F record verifier PASS
echo '{"session_id":"S","agent_id":"x","agent_type":"factory-verifier"}' | $F hook subagent-stop | grep -q block && echo "ok verifier must record" || bad subagent-stop
$F checks; no_ "verifier pass before the evals ran" $F record verifier PASS; $F run-evals
no_ "verifier pass with an unexplained failing eval" $F record verifier PASS; yes_ "verifier fail" $F record verifier FAIL; cp $X/r $D/judge/report.md; C=$(sed "s/Code: //" $X/r)
echo '{"code":"'$C'","requirements":[{"id":"AC1","met":true,"evidence":"e"},{"id":"AC2","met":true,"evidence":"e"}],"rubric":[{"id":"E4","pass":true,"evidence":"e"}]}' > $D/judge/grades.json
no_ "judge pass with failing edge eval" $F record judge PASS; yes_ "judge fail" $F record judge FAIL
no_ "finish early" $F finish; $F rework; no_ "repair without tasks" $F plan-ok
echo 'process.exit(0)' > $D/evals/e2.mjs; no_ "tampered eval" $F run-evals
echo 'import {sub} from "../../../../src/sub.mjs"; try{sub("a",1)}catch{process.exit(0)} process.exit(1)' > $D/evals/e2.mjs
python3 - $D <<'P'
import json,sys
p=sys.argv[1]+"/plan.json";d=json.load(open(p));d["tasks"].append({"id":"R1-1","title":"reject","goal":"g","files":["src/sub.mjs"],"done_when":"d"});json.dump(d,open(p,"w"))
P
yes_ "repair plan" $F plan-ok; $F wave
echo 'export const sub=(a,b)=>{if(typeof a!=="number"||typeof b!=="number")throw new TypeError("n");return a-b};' > src/sub.mjs
$F task-done R1-1; no_ "stale verifier verdict" $F finish; C=$(code); no_ "report from the last round" $F record verifier PASS
echo "Code: $C" | tee $D/verifier/report.md > $D/judge/report.md; $F run-evals; yes_ "verifier pass" $F record verifier PASS; no_ "grades from the last round" $F record judge PASS
python3 - $D $C <<'P'
import json,sys
p=sys.argv[1]+"/judge/grades.json";d=json.load(open(p));d["code"]=sys.argv[2];json.dump(d,open(p,"w"))
P
yes_ "judge pass" $F record judge PASS; $F next
echo m > $D/memory/report.md; perl -pi -e 's/^- Never skip/- Maybe skip/' CLAUDE.md; no_ "memory edits outside markers" $F record memory
perl -pi -e 's/^- Maybe skip/- Never skip/' CLAUDE.md; perl -pi -e 's/^(<!-- factory:rules:start -->)/$1\n- Validate numeric input, because strings subtract to NaN. (2026-12-24)/' CLAUDE.md; yes_ memory $F record memory
echo '//x' >> src/sub.mjs; no_ "edit after verdict" $F finish; perl -ni -e 'print unless m{^//x}' src/sub.mjs
git add src; git commit -qm sneaky; no_ "sneaky commit" $F finish; git reset -q --soft HEAD~1; git reset -q
yes_ finish $F finish; cat $X/o; $F status; echo '//x' >> src/sub.mjs; $F status
hook allow main Bash '{"command":"git commit -m x"}'
echo "failures: $fails"; exit $((fails > 0))
