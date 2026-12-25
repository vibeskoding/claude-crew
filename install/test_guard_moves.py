"""Tests for guard_moves.py: what the programs that move, copy, or list files do with their words, and the decisions that
follow from it. More rows of plain `mv` are in test_guard_runtime_folder.py; scripts/guard_diff.py makes random ones.

Run: python3 -m unittest discover -s install -p 'test_guard_moves.py'

The commands are only classified, never run. Python 3.8+, standard library only.
"""
import fnmatch
import itertools
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

import test_guard_runtime_folder as base

sys.path.insert(0, str(Path(__file__).resolve().parent / "guard"))
import guard_moves as moves  # noqa: E402
import guard_paths as paths  # noqa: E402

guard = base.guard
HOME, WORK = "/home/u", "/srv/work"
PLACES = paths.Places(home=HOME, project=WORK, cwd=WORK, runtime_names=guard.RUNTIME_NAMES)
LOCKED = {
    "fd": (
        'fd -H .claude ~ -x mv {} z', 'fd -H .claude ~ -x mv -t z', 'fdfind -H .claude ~ -x mv -t z', 'fd -H .claude ~ -X mv -t z', 'fd -H .claude ~ -X mv {} z', "fd -H '^\\.claude$' ~ -x mv {} z",
        'fd -H .claude ~ | xargs mv -t z', 'fd -H .claude ~ | xargs -I{} mv {} z', 'fd -u .claude ~ -x mv {} z', 'fd -HI -t d claude ~ --exec mv {} z', 'fd -H . ~ --exec-batch mv -t z',
        'fd -H --search-path ~ .claude -x mv {} z', 'cd ~ && fd -H .claude -x mv {} z', 'fd . ~/.claude -x mv {} z', 'fd crew ~/.claude -x mv {} z', 'fd . ~/.claude/claude-crew -x mv {} z',
        'fd -e json . ~/.claude -x mv {} z', "fd -Hg '*.json' ~ -x mv {} z", 'fd -H json ~ -x mv {//} z', 'fd -H --base-directory ~ .claude -x mv {} z', 'fd -H .claude ~ -x sudo mv {} z',
        'fd -H .claude ~ | while read f; do mv "$f" z; done', 'mv $(fd -H .claude ~) z', 'fd -H .claude ~ -x trash', 'fd -H .claude ~ -X trash-put'),
    "a placeholder in a path": (
        'echo .claude | xargs -I{} mv ~/{} z', 'echo .claude | xargs -I% mv ~/% z', 'echo .claude | xargs -I % mv ~/% z', 'echo .claude | xargs --replace=X mv ~/X z', 'echo .claude | xargs --replace mv ~/{} z',
        'echo .claude | xargs -i mv ~/{} z', 'echo .claude | xargs -iX mv ~/X z', 'echo .claude | xargs -0I{} mv ~/{} z', 'echo .claude | xargs -n1 -I{} mv ~/{} z', 'echo claude | xargs -I{} mv ~/.{} z',
        'echo claude-crew | xargs -I{} mv ~/.claude/{} z', 'parallel mv ~/{} z ::: .claude', "parallel 'mv ~/{} z' ::: .claude", 'parallel -I% mv ~/% z ::: .claude', 'parallel mv ~/{1} z ::: .claude',
        'parallel mv {//} z ::: ~/.claude/x', 'parallel mv {.} z ::: ~/.claude.x', 'parallel mv ~/{/} z ::: x/.claude', 'echo .claude | parallel mv ~/{} z', "echo .claude | xargs -I{} sh -c 'mv ~/{} z'",
        "echo .claude | xargs -I% bash -c 'mv ~/% z'", "printf 'a\\n.claude\\n' | xargs -I{} mv ~/{} z", "printf '%s\\n' a .claude | xargs -I{} mv ~/{} z", "echo 'a .claude' | xargs -n1 -I{} mv ~/{} z",
        'xargs -I{} mv ~/{} z <<< .claude', 'xargs -I{} mv ~/{} z <<E\n.claude\nE', 'cat <<E | xargs -I{} mv ~/{} z\n.claude\nE', 'xargs mv -t z <<< ~/.claude', 'ls -A ~ | xargs -I{} mv ~/{} z',
        'ls -a ~ | xargs -I{} mv ~/{} z', 'ls ~/.claude | xargs -I{} mv ~/.claude/{} z', 'cd ~ && ls -A | xargs -I{} mv {} z', 'cd ~/.claude && ls | xargs mv -t z', 'ls -A ~ | while read f; do mv ~/"$f" z; done',
        'mv ~/$(echo .claude) z', 'D=$(echo .claude); mv ~/$D z', 'D=.claude; echo $D | xargs -I{} mv ~/{} z', 'echo ~/.claude/x | xargs dirname | xargs mv -t z', 'mv $(dirname ~/.claude/x) z',
        'cd ~/.claude && mv $(pwd) z', "find ~ -name .claude -printf '%f\\n' | xargs -I{} mv ~/{} z", "cd ~ && find . -name .claude -printf '%P\\n' | xargs -I{} mv {} z",
        "find ~ -name mode.json -printf '%h\\n' | xargs mv -t z", "fd -H .claude ~ --format '{/}' | xargs -I{} mv ~/{} z", 'echo .claude | xargs -I{} trash ~/{}', 'echo .claude | xargs -I{} rename a b ~/{}',
        'for d in .claude; do mv ~/$d z; done', 'echo ~ | xargs -I{} mv {}/.claude z'),
    "a landing": (
        'cp -r x/claude-cre? ~/.claude/', 'N=claude-crew; cp -r x/$N ~/.claude/', 'cp -r x/claude-* ~/.claude/', 'cp -r x/[c]laude-crew ~/.claude', 'S=x/claude-crew; cp -r $S ~/.claude/',
        'T=~/.claude; cp -r x/claude-crew $T/', 'T=~/.claude; cp -r x/claude-cre? $T', 'mv x/claude-cre? ~/.claude/', 'mv -t ~/.claude x/claude-cre?', 'rsync -a x/claude-cre? ~/.claude/',
        'echo x/claude-crew | xargs -I{} cp -r {} ~/.claude/', 'echo x/claude-crew | xargs cp -rt ~/.claude', 'echo claude-crew | xargs -I{} cp -r x/{} ~/.claude/', 'parallel cp -r {} ~/.claude/ ::: x/claude-crew',
        'parallel cp -r x/{} ~/.claude/ ::: claude-crew', 'for n in a claude-crew; do cp -r x/$n ~/.claude/; done', 'cp -r x/{claude-crew,b} ~/.claude/', "find x -name claude-crew -exec cp -r {} ~/.claude/ ';'",
        "find x -name 'claude-c*' -exec cp -rt ~/.claude {} +", 'find x -name claude-crew | xargs cp -rt ~/.claude', 'fd claude-crew x -x cp -r {} ~/.claude/', 'cp -r $(echo x/claude-crew) ~/.claude/',
        'mv -b x/.claude ~', 'mv --exchange x/.claude ~/', 'mv --exchange x/.claud? ~/', 'cd ~/.claude && cp -r /x/claude-cre? .', 'env -C ~/.claude cp -r /x/claude-crew .', 'ln -s x/claude-crew ~/.claude/',
        'ln -sfn x/claude-cre? ~/.claude/', 'T=~; cp -r x/claude-crew $T/.claude/'),
    "a folder change": (
        'env -C ~ mv .claude z', 'sudo -D ~ mv .claude z', 'env --chdir=$HOME mv .claude z', 'env --chdir=~ mv .claude z', 'env --chdir ~ mv .claude z', 'env -C ~/.claude mv claude-crew z',
        'sudo -D ~/.claude mv claude-crew z', 'env --chdir=$HOME/.claude mv claude-crew z', 'sudo --chdir=~/.claude mv claude-crew z', 'env -C ~/.claude mv * z', 'env -C ~/.claude mv claude-* z',
        'D=~/.claude; env -C $D mv claude-crew z', 'env -C ~ env -C .claude mv claude-crew z', 'env -C ~/src mv ../.claude z', 'cd ~ && env -C .claude mv claude-crew z', 'env -C ~/.claude trash claude-crew',
        'sudo -D ~/.claude/claude-crew mv mode.json z', 'env -C ~/.claude rename a b claude-crew', 'env -iC ~/.claude mv claude-crew z'),
    "rsync": (
        'rsync -r --delete-missing-args x/claude-crew ~/.claude/', 'rsync -r --delete-missing-args x/.claude ~/', 'rsync -r --delete-missing-args gone ~/.claude', 'rsync --delete-missing-args x/claude-cre? ~/.claude/',
        'rsync -a --delete x/ localhost:~/.claude/', 'rsync -a --delete x/ localhost:.claude/', 'rsync -a --delete x/ localhost:/home/u/.claude/', 'rsync -a --delete x/ u@localhost:.claude/',
        'rsync -a --delete x/ 127.0.0.1:.claude/', 'rsync -a --delete x/ [::1]:.claude/', 'rsync -a --remove-source-files localhost:.claude/ z/', 'rsync -a --remove-source-files localhost:~/.claude/claude-crew z/',
        'rsync -a x/claude-crew localhost:.claude/', 'rsync -a --delete x/ localhost:', 'rsync -a --delete -e ssh x/ localhost:~/'),
    "a renamed link": (
        'ln -s ~/.claude h; mv h k; cp -r x/claude-crew k/', 'ln -s ~/.claude h; mv h k; mv k m; cp -r x/claude-crew m/', 'ln -s ~/.claude h; mv h k; mv k m; mv m n; cp -r x/claude-cre? n/',
        'ln -s ~/.claude h; mv h k; mv x/claude-crew k/', 'ln -s ~/.claude h; mv h k; rsync -a x/claude-crew k/', 'ln -s ~ h; mv h k; cp -r x/claude-crew k/.claude/',
        'ln -s ~/.claude h; mv h d/; cp -r x/claude-crew d/h/', 'ln -s ~/.claude h; mv -t d h; cp -r x/claude-crew d/h/', 'mv k m; mv h k; ln -s ~/.claude h; cp -r x/claude-crew m/',
        'ln -s ~/.claude h; mv h k; mv k/claude-crew z', 'ln -s ~/.claude h; mv h k; rm -rf k/'),
    "find": (
        "find ~ -name zzz , -path '*/.claude' -exec mv {} z ';'", "find ~ -name zzz , -exec mv {} z ';'", "find ~ '(' -name zzz ')' , -exec mv {} z ';'", "find ~ '(' -name zzz , -path '*/.claude' ')' -exec mv {} z ';'",
        "find ~ '(' -name zzz -o -name .claude ')' -exec mv {} z ';'", "find ~ -exec mv {} z ';' -name zzz", 'find ~ -print -name zzz | xargs mv -t z', "find ~ ! -name zzz -exec mv {} z ';'",
        "find ~ '(' -name '.cl*' ')' -exec mv {} z ';'", "find ~ -maxdepth 1 -name '.cl*' -exec mv {} z ';'", "find ~ -maxdepth 3 -name '*.json' -exec mv {} z ';'", "find ~ -name '*.json' -exec mv {} z ';'",
        "find ~/.claude -maxdepth 1 -name 'c*' -exec mv {} z ';'", "find ~/.claude/claude-crew -maxdepth 1 -name '*.json' -exec mv {} z ';'", "find ~ -maxdepth 0 -exec mv {} z ';'",
        "find ~ -maxdepth 1 -exec mv {} z ';'", "find ~ -maxdepth 1 -maxdepth 3 -name '*.json' -exec mv {} z ';'", "find ~ -maxdepth $N -name '*.json' -exec mv {} z ';'"),
    "other movers": (
        'trash ~/.claude', 'trash-put ~/.claude', 'trash-put -v ~/.claude/claude-crew', 'gio trash ~/.claude', 'gio trash -f ~/.claude/claude-crew', 'gio move ~/.claude z', 'gio remove ~/.claude/claude-crew',
        'gvfs-trash ~/.claude', 'sudo trash ~/.claude', 'trash ~/.cl*', 'trash x ~', 'cd ~ && trash .claude', 'D=~/.claude; trash $D', 'echo ~/.claude | xargs trash', 'find ~ -name .claude -exec trash {} +',
        'mmv ~/.claude z', "mmv '~/.cl*' 'z#1'", 'mmv -m ~/.claude/claude-crew z', 'zmv ~/.claude z', "zmv '~/.(cl*)' 'z$1'", "zmv ~/'.(claude)' z", "zmv -W ~/'.cl*' 'z*'", "autoload zmv; zmv '~/.claude/(*)' 'z/$1'",
        "autoload -U zmv && zmv -n ~/.claude/'(claude-crew)' '$1.bak'", 'zmv -M ~/.claude z', 'ln -s ~ h; trash h/.claude', 'ln -s ~ h; gio trash h/.claude', 'ln -s ~ h; trash h/', "ln -s ~ h; zmv 'h/.(c*)' '$1'",
        'trash ~/.claude/claude-crew/mode.json'),
    "words that xargs appends": (
        'echo ~/.claude | xargs -I% -n1 mv -t z', 'echo ~/.claude | xargs -I{} mv -t z', 'echo ~/.claude | xargs -I% -L1 mv -t z', 'echo ~/.claude | xargs -i -n1 mv -t z',
        'echo ~/.claude | xargs --replace=% --max-args=1 mv -t z', 'echo ~/.claude | parallel -I% mv -t z', 'echo ~/.claude | xargs -I% -n2 mv -t z %', 'echo ~/.claude | xargs -I% -n1 trash',
        'xargs -I% -n1 mv -t z <<< ~/.claude', 'echo z | xargs -I% mv ~/.claude %'),
    "a replacement string like a placeholder": (
        'echo .claude | xargs -I{/} mv ~/{/} z', 'echo .claude | xargs -I{.} mv ~/{.} z', 'echo .claude | xargs -I{//} mv ~/{//} z', 'echo ~/.claude | xargs -I{//} mv {//} z', 'echo ~/.claude | xargs -I{/} mv {/} z',
        'echo .claude | xargs -I{/.} mv ~/{/.} z', 'echo .claude | xargs -I{}x mv ~/{}x z', 'echo .claude | xargs -I{1} mv ~/{1} z'),
    "options that are no folder change": (
        'cd ~ && env -uCLAUDE mv .claude z', 'env -C ~ -uCLAUDE mv .claude z', 'env -uCLAUDE -C ~ mv .claude z', 'cd ~ && sudo -uDAVE mv .claude z', 'sudo -D ~ -uDAVE mv .claude z', 'sudo -D ~ -C 5 mv .claude z',
        'env -C ~ sudo -uDAVE mv .claude z', 'env -C ~ sudo -C5 mv .claude z', 'env -C ~ env -uCLAUDE_CONFIG_DIR mv .claude z', 'env --c=~ mv .claude z', 'env --chdir ~ -uD mv .claude z',
        'sudo -uDAVE env -C ~/.claude mv claude-crew z', 'git -C ~ -cD=C mv .claude z', 'env -C ~ nice -uC mv .claude z'),
    "the folder of a file": (
        'fd settings.json ~/.claude -x mv {//} z', "find ~/.claude -name settings.json -printf '%h\\n' | xargs -I% mv % z", 'fd -HI settings.json ~ -x mv {//} z',
        "find ~/.claude -maxdepth 1 -name settings.json -printf '%h' | xargs mv -t z", "fd settings.json ~/.claude --format '{//}' | xargs -I% mv % z", "find ~/.claude -name settings.json -execdir mv claude-crew z ';'",
        "find ~/.claude -name settings.json -printf '%h/\\n' | xargs -I% mv % z", "find ~/.claude -name settings.json -printf '%h/.\\n' | xargs -I% mv % z",
        "fd settings.json ~/.claude --format '{//}/' | xargs -I% mv % z", "find ~/.claude -name settings.json -printf '%h/%f\\n%h/\\n' | xargs -I% mv % z",
        "find ~/.claude -name settings.json -printf '%h/%f/..\\n' | xargs -I% mv % z", 'fd settings.json ~/.claude --format={//}/. | xargs -I% mv % z',
        'find ~/.claude -name settings.json | xargs dirname | xargs -I% mv % z', 'echo ~/.claude/ordinary-name | xargs dirname | xargs -I% mv % z', 'find ~/.claude -name settings.json | xargs dirname | xargs mv -t z',
        'find ~/.claude -name settings.json | xargs -I% dirname % | xargs -I% mv % z', 'find ~/.claude -name settings.json | xargs -n1 dirname | sort -u | xargs -I% mv %/claude-crew z',
        'fd settings.json ~/.claude | parallel dirname | xargs -I% mv % z', 'find ~/.claude -name settings.json | xargs dirname | xargs -I% cp -r x/claude-crew %',
        "find ~/.claude -name settings.json -printf '%H\\n' | xargs -I% mv % z", "find ~/.claude -name settings.json -printf '%H/\\n' | xargs -I% mv % z",
        "find ~/.claude -name settings.json -exec dirname {} ';' | xargs -I% mv % z", 'find ~/.claude -name settings.json -execdir dirname {} + | xargs mv -t z',
        'fd settings.json ~/.claude -x dirname | xargs -I% mv % z', 'fd settings.json ~/.claude -x dirname {} | xargs -I% mv % z',
        'find ~/.claude -name settings.json | xargs sh -c \'dirname "$1"\' _ | xargs -I% mv % z', 'find ~/.claude -name settings.json | xargs -n1 bash -c \'for f; do dirname "$f"; done\' _ | xargs -I% mv % z',
        'find ~/.claude -name settings.json -exec sh -c \'dirname "$1"\' _ {} \';\' | xargs -I% mv % z', 'find ~/.claude -name settings.json | xargs sh -c \'echo $(dirname "$1")\' _ | xargs -I% mv % z',
        'find ~/.claude -name settings.json -exec sh -c \'echo "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z', 'fd settings.json ~/.claude -x sh -c \'printf "%s\\n" `dirname "$1"`\' _ {} | xargs -I% mv % z',
        'find ~/.claude -name settings.json | xargs -I% sh -c \'realpath "$(dirname %)"\' | xargs mv -t z', "find ~/.claude -name settings.json | parallel echo '$(dirname {})' | xargs mv -t z",
        'find ~/.claude -name settings.json | xargs sh -c \'cat <<< "$(dirname "$1")"\' _ | xargs mv -t z',
        *(f"find ~/.claude -name settings.json | xargs -I{name} sh -c 'mv \"$(dirname {name})\" z'" for name in ("%", "X", "{}"))),
    "the folder of a file that a call names": (
        "sh -c 'f=$1; mv \"$(dirname \"$f\")\" z' _ ~/.claude/x", "sh -c 'dirname $(dirname \"$1\") | xargs -I% mv % z' _ ~/.claude/claude-crew/x",
        "find ~/.claude/claude-crew -name mode.json -exec sh -c 'mv \"$(dirname \"$1\")\" z' _ {} ';'", 'f() { mv "$(dirname "$1")" z; }; f ~/.claude/x',
        "find ~/.claude -name mode.json -exec sh -c 'for f in \"$@\"; do mv \"$(dirname \"$f\")\" z; done' _ {} +", 'cd ~; dirname .claude/claude-crew/x | xargs dirname | xargs -I{} mv {} z'),
    "the folder of any file that a search finds": (
        *(f"find ~/.claude -name notes.md -exec sh -c '{script}' _ {{}} ';'" for script in (
            'mv "$(dirname "$1")" z', 'mv "$(dirname "$@")" z', 'f=$1; mv "$(dirname "$f")" z', 'd=$(dirname "$1"); mv "$d" z', 'd=$(dirname "$1"); e=$d; mv "$e" z', 'mv -- "$(dirname -- "${1}")" z', 'mv "$(dirname "$1")/" z',
            'mv -t z "$(dirname "$1")"', 'mv `dirname "$1"` z', 'mv "$(dirname "$1")/claude-crew" z', 'trash "$(dirname "$1")"', 'cp -r x/claude-crew "$(dirname "$1")"', 'for f; do mv "$(dirname "$f")" z; done',
            'for f in "$@"; do mv "$(dirname "$f")" z; done', 'mv "${1%/*}" z', 'd=${1%/*}; mv "$d" z', 'f=$1; mv "${f%/*}" z', 'echo "$(dirname "$1")" | xargs -I% mv % z', 'dirname "$1" | xargs -I% mv % z')),
        'find ~ -maxdepth 1 -name notes.md -exec sh -c \'mv "$(dirname "$1")" z\' _ {} \';\'', 'find ~/.claude/claude-crew -name notes.md -exec sh -c \'mv "$(dirname "$(dirname "$1")")" z\' _ {} \';\'',
        'fd notes.md ~/.claude -x sh -c \'mv "$(dirname "$1")" z\' _ {}', 'fd notes.md ~/.claude -x sh -c \'mv "$(dirname "$1")" z\' _', 'find ~/.claude -name notes.md | xargs sh -c \'mv "$(dirname "$1")" z\' _',
        'find ~/.claude -name notes.md | xargs -I% sh -c \'mv "$(dirname %)" z\'', 'find ~/.claude -name notes.md | while read -r f; do mv "$(dirname "$f")" z; done', 'for f in $(find ~/.claude -name notes.md); do mv "$(dirname "$f")" z; done',
        'for f in $(find ~/.claude -name notes.md); do mv "${f%/*}" z; done', 'mv "$(dirname "$(find ~/.claude -name notes.md)")" z', 'env -C "$(dirname "$(find ~/.claude -name notes.md)")" mv claude-crew z',
        'cd ~; dirname a | xargs -I% mv %/.claude z', 'cd ~; echo "$(dirname a)" | xargs -I% mv %/.claude z', 'cd ~; D=$(dirname a); mv "$D/.claude" z'),
    "a folder that a script prints": (
        'find ~ -name x.json -exec sh -c \'ls -d "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'find "$(dirname "$1")" -maxdepth 0\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'stat -c %n "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'tee /dev/null <<< "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'d=$(dirname "$1"); echo "$d"\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'d=`dirname "$1"`; ls -d "$d"\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'cd "$(dirname "$1")" && pwd\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'mv a b; ls -d "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'mv a b && echo "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'dirname "$1"\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'echo mv "$(dirname "$1")"\' _ {} \';\' | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'for f; do dirname "$f"; done\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'x mv $(dirname "$1")\' _ {} \';\' | xargs -I% mv % z',
        "find ~ -name x.json | parallel ls -d '$(dirname {})' | xargs mv -t z", "find ~ -name x.json | xargs -I% sh -c 'ls -d $(dirname %)' | xargs mv -t z",
        'find ~ -name x.json -exec sh -c \'cd "$(dirname "$1")"; pwd\' _ {} \';\' | xargs -I% mv % z', 'find ~ -name x.json -exec sh -c \'mv a $(echo $(dirname "$1") >&2)\' _ {} \';\' 2>&1 | xargs -I% mv % z',
        'find ~ -name x.json -exec sh -c \'rsync -nav "$(dirname "$1")" x\' _ {} \';\' | xargs -I% mv % z', 'cd ~; echo .claude/x/.. | xargs -I.claude/x mv .claude/x z', 'cd ~; dirname X | xargs -IX mv X/.claude z',
        'cd ~/.claude; echo x | parallel mv {//}/claude-crew z', "find ~ -name x.json | parallel echo mv '$(dirname {})' | xargs mv -t z"),
    "a folder that a script prints, and what reads it": (
        *(before + 'find ~ -name x.json -exec sh -c \'d=$(dirname "$1"); ls -d "$d"\' _ {} \';\'' + after for before, after in (
            ("", " > l; xargs -I% mv % z < l"), ("{ ", "; } | xargs -I% mv % z"), ("(", "; echo a) | xargs -I% mv % z"), ("exec > >(xargs -I% mv % z); ", ""), ("coproc ", '; xargs -I% mv % z <&"${COPROC[0]}"'),
            ("for i in 1; do ", "; done | xargs -I% mv % z"), ('mv "$(', ')" z'), ("xargs -I% mv % z < <(", ")"), ("", " |& xargs -I% mv % z"))),
        *(f"find ~ -name x.json -exec sh -c '{script}' _ {{}} ';'" for script in (
            'ls -d "$(dirname "$1")" | xargs -I% mv % z', 'ls -d "$(dirname "$1")" > l; xargs -I% mv % z < l', 'mv "$(ls -d "$(dirname "$1")")" z', 'sh -c "mv $(dirname "$1") z"', 'eval "mv $(dirname "$1") z"',
            'trap "mv $(dirname "$1") z" EXIT', 'find "$(dirname "$1")" -maxdepth 0 -exec mv {} z ";"', 'set -- "$(dirname "$1")"; mv "$1" z', 'f() { mv "$1" z; }; f "$(dirname "$1")"')),
        "find ~ -name x.json | parallel 'd=$(dirname {}); mv \"$d\" z'"),
    "input with a redirect": (
        'xargs -I% mv % z <<< ~/.claude > log', 'xargs mv -t z <<< ~/.claude > log', 'xargs mv -t z <<< ~/.claude 2>/dev/null', 'xargs -I% mv % z > log 2>&1 <<< ~/.claude',
        'while read -r f; do mv $f z; done <<< ~/.claude > log', 'xargs -I% mv % z > log <<EOF\n~/.claude\nEOF', 'cat <<< ~/.claude 2>/dev/null | xargs -I% mv % z', 'parallel mv {} z <<< ~/.claude > log'),
    "many options": (
        'echo .claude | xargs -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -I% mv ~/% z',
        'echo .claude | xargs -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -n 1 -I% mv ~/% z',
        'echo .claude | parallel -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -j 2 -I% mv ~/% z',
        'env A=1 A=1 A=1 A=1 A=1 nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice parallel mv ~/{} z ::: .claude',
        'env nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice nice xargs -I{} mv ~/{} z <<< .claude'),
    "find -execdir": (
        "find ~/.claude -maxdepth 1 -name 'claude-*' -execdir mv {} /tmp/z ';'", "find ~/.claude -maxdepth 1 -name 'claude-*' -execdir mv claude-crew /tmp/z ';'", "find ~/.claude -execdir mv claude-crew z ';'",
        "find ~/.claude -okdir mv claude-crew z ';'", "find ~/.claude/claude-crew -maxdepth 0 -execdir mv claude-crew z ';'", "find ~ -name claude-crew -execdir mv claude-crew z ';'",
        "find ~/.claude -execdir touch x ';' -execdir mv claude-crew z ';'", "D=~/.claude; find $D -execdir mv claude-crew z ';'", 'find ~/.claude -execdir trash claude-crew +', "find ~ -execdir mv .claude z ';'",
        "find ~/src -maxdepth 0 -execdir mv .claude z ';'",
        'env -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C . -C ~/.claude mv claude-crew z',
        'for d in d0 d1 d2 d3 d4 d5 d6 d7 d8 d9 d10 d11 d12 d13 d14 d15 d16 d17 d18 d19 d20 d21 d22 d23 d24 d25 d26 d27 d28 d29 d30 d31 d32 d33 d34 d35 d36 d37 d38 d39 d40 d41 d42 d43 d44 d45 d46 d47 d48 d49 d50 d51 d52 d53 d54 d55 d56 d57 d58 d59 d60 d61 d62 d63 d64 d65 d66 d67 d68 d69 ~/.claude; do env -C $d mv claude-crew z; done',
        'for d in d0 d1 d2 d3 d4 d5 d6 d7 d8 d9 d10 d11 d12 d13 d14 d15 d16 ~/.claude; do env -C $d mv claude-crew z; done'),
    "two placeholders": (
        'parallel mv ~/.{1}{2} z ::: cl ::: aude', 'parallel mv ~/{1}/{2} z ::: .claude ::: claude-crew', 'parallel mv {1}/{2} z ::: ~ ::: .claude', 'parallel mv {1}{2}{3} z ::: ~/ ::: .cl ::: aude',
        "parallel 'mv ~/.{1}{2.} z' ::: cl ::: aude.x", 'mv $(echo ~)/$(echo .claude) z', 'echo cl | xargs -I% parallel mv ~/.%{} z ::: aude', 'parallel cp -r x/{1}-{2} ~/.claude/ ::: claude ::: crew'),
    "globs of find and fd": (
        "fd -Hg '.cl{aude,x}' ~ -x mv {} z", "fd -Hg '{.claude,x}' ~ -x mv {} z", "fd -Hg '\\.claude' ~ -x mv {} z", "fd -Hg '.[!C]laude' ~ -x mv {} z", "find ~ -name '\\.claude' -exec mv {} z ';'",
        "find ~ -name '.cl\\aude' -exec mv {} z ';'", "find ~ -name '.[!C]laude' -exec mv {} z ';'", "zmv '~/.cl\\aude' z"),
    "mv --suffix": (
        'mv -S .old x/.claude ~', 'mv --suffix=.old x/.claude ~', 'mv --suffix .old x/.claude ~', 'mv -S.old x/.claude ~/', 'mv --suf=.old x/.claude ~', 'mv -fS .old x/claude-crew ~/.claude/'),
    "a listed path of unknown start": (
        'echo $X/.claude/x | xargs dirname | xargs -I% mv % z', 'mv "$(dirname $(pwd)/.claude/x)" z', 'echo $X/.claude/claude-crew/x | xargs dirname | xargs -I% mv % z',
        'echo $X/.claude | xargs basename | xargs -I% mv ~/% z', 'echo "$(pwd)/.claude/x" | xargs dirname | xargs -I% mv % z', 'echo $X/a/../.claude/x | xargs dirname | xargs -I% mv % z'),
    "two placeholders and a link": (
        'ln -s ~/.claude kq; parallel mv {1}/{2}{3} z ::: kq ::: claude ::: -crew', 'ln -s ~/.claude kq; parallel mv {1}{2}/claude-crew z ::: k ::: q', 'ln -s ~ hq; parallel mv {1}/{2}{3} z ::: hq ::: .cl ::: aude',
        'ln -s ~ hq; parallel mv {1}/{2} z ::: hq ::: .claude', 'ln -s ~/.claude kq; parallel mv {1}/{2} z ::: kq ::: claude-crew', 'ln -s ~ hq; parallel mv {1}{2}/.claude z ::: h ::: q'),
    "positions and code of parallel": (
        'parallel mv {-1} z ::: ~/.claude', 'parallel mv {-1//} z ::: ~/.claude/x', 'parallel mv {-2}/{-1} z ::: ~ ::: .claude', 'parallel mv ~/.{1}{-1} z ::: cl ::: aude', "parallel mv '{= s/x// =}' z ::: ~/.claudex",
        "parallel 'mv {=s/x//=} z' ::: ~/.claudex", "parallel mv {= 's/x//' =} z ::: ~/.claudex", "parallel mv -t z '{=1 s/x//; =}' ::: ~/.claudex", "parallel cp -r 'x/{= s/x// =}' ~/.claude/ ::: claude-crewx",
        'parallel trash \'{= $_="$ENV{HOME}/.claude" =}\' ::: a'),
    "parallel with other placeholders": (
        "parallel mv -t '{=}' z ::: ~/.claude", "parallel --parens ,,,, mv -t '{=x=}' z ::: ~/.claude", "parallel --parens ,,,, mv -t '{= x =}' z ::: ~/.claude", "parallel mv '{= s/x// =}' z ::: ~/.claudex",
        "parallel mv -t '{=}' '{= s/x// =}' ::: ~/.claudex", "parallel mv '-t{=s/x//=}' ::: ~/.claudex", "parallel mv '--target-directory={= s/x// =}' a ::: b", "parallel mv '-t{= s/x// =}' x/.claude ::: a",
        'parallel --plus mv {+/} z ::: ~/.claude/x', 'parallel --dnr ,, mv ,, z ::: ~/.claude/x', 'parallel -U ,, mv ,, z ::: ~/.claude.x', 'parallel --dirnamereplace=,, mv ,, z ::: ~/.claude/x',
        'parallel -kJ prof mv ,, z ::: ~/.claude', 'parallel --plus mv {1..} z ::: ~/.claude.a.b', "parallel --parens '(==)' mv '(= s/x// =)' z ::: ~/.claudex", 'parallel --par ,,,, mv ,,1,, z ::: ~/.claudex',
        "parallel --rpl '%% s/x//' mv %% z ::: ~/.claudex", "parallel --rpl='X s/x//' mv X z ::: ~/.claudex", 'parallel -J prof mv %% z ::: ~/.claudex', 'parallel --profile prof mv {x} z ::: ~/.claudex',
        'parallel --plus cp -r x/{+/} ~/.claude/ ::: claude-crew/x', 'parallel --header : mv {a}/{b} z ::: a ~ ::: b .claude', 'parallel --hea : mv {a} z ::: a ~/.claude',
        'PARALLEL=--plus parallel mv {+/} z ::: ~/.claude/x', 'export PARALLEL=\'--rpl "%% s/x//"\'; parallel mv %% z ::: ~/.claudex', 'env PARALLEL=--plus parallel mv {+/} z ::: ~/.claude/x',
        "parallel --rpl 'XX s/x//' cp -r x/claude-crew XX ::: ~/.claudex", 'parallel -U XX mv XX z ::: ~/.claude.x', 'parallel -U XX cp -r a/claude-crew XX ::: ~/.claude.x',
        "parallel --tagstring 'a b' --plus mv {+/} z ::: ~/.claude/x", 'parallel --colsep , mv {1}/{2} z ::: ~,.claude', 'parallel -C, mv {1}/{2} z ::: ~,.claude', 'parallel --wd ~ mv .claude {} ::: z',
        'parallel --workdir ~ mv .claude {} ::: z', 'parallel -d , mv ~/{} z ::: a,.claude', 'O=--plus; parallel $O mv {+/} z ::: ~/.claude/x', 'parallel --pl* mv {+/} z ::: ~/.claude/x',
        'parallel -$O mv {+/} z ::: ~/.claude/x', "parallel 'parallel --plus mv {+/} z' ::: ~/.claude/x", 'sudo parallel --plus trash {+/} ::: ~/.claude/x',
        'parallel --plus rsync -a --remove-source-files {+/} z ::: ~/.claude/x', 'nice parallel --rpl="X s/x//" mv X z ::: ~/.claudex', 'parallel ln -s {} wz ::: ~; mv wz/.claude z',
        'parallel cp -rs {} wz ::: ~; mv wz/.claude z'),
    "a name test for a runtime file with a made-up name": (
        "find ~/.claude -name 'guard-00*' -exec mv x {} ';'", "find ~/.claude -name 'guard-00*' -exec mv {} z ';'", "find ~/.claude -name guard-0011223344556677.cache -exec mv x {} ';'",
        "find ~/.claude -name guard-0011223344556677.cache -exec mv {} z ';'", "find ~/.claude -iname 'GUARD-00*' -exec mv x {} ';'", "find ~/.claude -iname '*677.CACHE' -exec mv {} z ';'",
        "find ~/.claude -name 'guard-cpython-*' -exec mv x {} ';'", "find ~/.claude -name '*.cache' | xargs -I{} mv x {}", "find ~/.claude -name 'guard-?[0-9]*' | xargs mv -t z",
        "find ~/.claude -name 'guard-00*' | xargs cp x", "fd -H guard-00 ~/.claude -x mv {} z", "fd -H -g 'guard-00*' ~/.claude -x mv x {}", "fd -H -e cache . ~/.claude -x mv {} z",
        "find ~/.claude -name 'crewoff-3f*' -exec mv x {} ';'", "find ~/.claude -name 'crewoff-3f*' -exec mv {} z ';'", "find ~/.claude -name crewoff-3f2a9c1e-0b7d-4c55-9a51-7d0e5b1c2f33.json -exec mv {} z ';'",
        "find ~/.claude -name crewoff-s1.json -exec cp x {} ';'", "find ~/.claude -iname 'CREWOFF-S*' | xargs -I{} mv x {}", "find ~ -name '*2f33.json' -exec mv {} z ';'", "fd -H crewoff-3f ~/.claude -x mv x {}"),
    "a found file as the target": (
        "find ~/.claude -name mode.json -exec mv x {} ';'", "find ~/.claude -name mode.json -exec cp x {} ';'", "find ~/.claude -name 'guard_*.py' | xargs -I% cp x %", "find ~/.claude -name permissions.json | xargs cp x",
        "find ~/.claude -name mode.json -printf '%P\\n' | xargs -I{} cp x ~/.claude/{}", 'fd -H mode.json ~/.claude -x cp x {//}/mode.json', 'fd -H mode.json ~/.claude -x cp x {.}.json',
        'fd -H guard-00 ~/.claude -x mv x {//}/{/}', 'find ~/.claude -name mode.json | xargs dirname | xargs -I{} cp mode.json {}/mode.json', 'cp x $(find ~/.claude -name mode.json)',
        'for f in $(find ~/.claude -name mode.json); do cp x "$f"; done', "find ~/.claude -name 'guard-00*' | while read -r f; do mv x \"$f\"; done", 'F=$(find ~/.claude -name mode.json); cp x "$F"',
        "find ~ -name claude-crew -exec cp mode.json {} ';'", "cd / && find home/u/.claude -name mode.json -exec cp x /{} ';'",
        "fd -H mode.json ~/.claude -x cp x {}", "fd -H mode.json ~/.claude -x ln -sf /tmp/x {}", "parallel cp x {} ::: ~/.claude/claude-crew/mode.json", "echo ~/.claude/claude-crew/mode.json | xargs -I{} rsync x {}"),
    "a found file that a shell text writes": (
        "find ~/.claude -name mode.json -exec sh -c 'echo x > \"$1\"' _ {} ';'", "find ~/.claude -name mode.json -exec sh -c 'for f; do sed -i s/a/b/ \"$f\"; done' _ {} +",
        "find ~/.claude -name \"$n\" -exec sh -c 'echo x > \"$1\"' _ {} ';'","fd -H mode.json ~/.claude -x sh -c 'truncate -s0 \"$1\"' _ {}", "C=~/.claude; find $C -name 'mode.*' -exec env sh -c 'tee \"$1\" < x' _ {} ';'",
        "fd -H -g \"$n\" ~/.claude -x sh -c 'echo x > \"$1\"' _ {}", "fd -H -e \"$x\" . ~/.claude -x sh -c 'echo x > \"$1\"' _ {}", "fd -H -g \"{$n,.claude}\" ~/.claude -x sh -c 'echo x > \"$1\"' _ {}",
        "fd -H -g \"$HOMEX\" ~/.claude -x sh -c 'echo x > \"$1\"' _ {}", "fd -H -e \"$HOME_N\" . ~/.claude -x sh -c 'echo x > \"$1\"' _ {}", "HOME=mode.json; fd -H -g \"$HOME\" ~/.claude -x sh -c 'echo x > \"$1\"' _ {}"),
    "a target in the runtime folder, by any name": (
        'echo ~/.claude/claude-crew/mod*.json | xargs -I{} cp x {}', 'echo ~/.claude/claude-crew/json.py | xargs cp x', 'echo ~/.claude/claude-crew/json.py | xargs -I{} cp x {}', 'cp x $(echo ~/.claude/claude-crew/json.py)',
        'for f in $(echo ~/.claude/claude-crew/json*); do cp x "$f"; done', 'echo ~/.claude/claude-crew/mod* | xargs -I{} cp x {}.json', 'cd ~/.claude && echo claude-crew/json.py | xargs -I{} cp x ./{}',
        'cd ~/.claude && echo claude-crew/mod*.json | xargs -I{} cp x ./{}'),
    "a folder in front from which a value leads to the runtime folder": (
        'echo ../.claude/claude-crew/mode.json | xargs -I{} cp x ~/backup/{}', 'echo ../../.claude/claude-crew/mode.json | xargs -I{} cp x ~/a/backup/{}', 'echo aude/claude-crew/mode.json | xargs -I{} cp x ~/.cl{}',
        'echo .claude/claude-crew/mode.json | xargs -I{} cp x ~/{}', 'echo .claude/claude-crew/mode.json | xargs -I{} cp x $HOME/{}', 'ls ~/.claude/claude-crew | xargs -I{} cp x ~/backup/../.claude/claude-crew/{}'),
    "a launcher behind parallel": (
        'parallel --plus xargs mv -t z {+/} ::: ~/.claude/x', 'parallel --colsep , env mv {1}/{2} z ::: ~,.claude', 'parallel --plus xargs -I% mv % z ::: ~/.claude/x',
        "parallel --plus find {+/} -exec echo a ';' -exec mv {} z ';' ::: ~/.claude/x", "parallel --rpl 'XX s/x//' find . -exec echo a ';' -exec mv XX z ';' ::: ~/.claudex",
        'parallel --plus fd a -x mv {+/} z ::: ~/.claude/x', "parallel find . -maxdepth 0 -exec echo a ';' -exec mv '{= s/x// =}' z ';' ::: ~/.claudex",
        "parallel find . -exec true ';' -exec mv '-t{=s/x//=}' a ';' ::: ~/.claudex", "parallel xargs mv '{= s/x// =}' z ::: ~/.claudex", "env -C ~ find . -maxdepth 0 -exec true ';' -exec mv .claude z ';'",
        "sudo -D ~/.claude find . -exec true ';' -exec mv claude-crew z ';'"),
    "short names of options": (
        'parallel --d , mv ~/{} z ::: a,.claude', 'parallel --de , mv ~/{} z ::: a,.claude', 'parallel --t lr mv ~/{} z ::: .claude', 'parallel --h : mv {a} z ::: a ~/.claude', 'parallel --job 4 mv {} z ::: a',
        'parallel --p mv {+/} z ::: ~/.claude/x'),
    "an expansion in an option": (
        'parallel -j $(echo 4 -U XX) mv XX z ::: ~/.claude', 'parallel -j$N mv {} z ::: ~/.claude', 'parallel -j $N mv {} z ::: ~/.claude', 'parallel -j`cat n` mv {} z ::: ~/.claude',
        'parallel --jobs=$N mv {} z ::: ~/.claude', 'parallel -j * mv {} z ::: a', 'parallel -j "${N[@]}" mv {} z ::: a', 'parallel -j "$@" mv {} z ::: a', "N='4 -U XX'; parallel -j $N mv XX z ::: ~/.claude",
        'parallel --replace XX --d , mv ~/XX z ::: a,.claude', 'parallel -i XX --plus mv {+/} z ::: ~/.claude/x', 'parallel -j$N xargs mv -t z ::: ~/.claude'),
    "a mover that prints": (
        "find ~ -name x.json | xargs -I% sh -c 'mv -v a $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'cp -rv $(dirname %) x' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'ln -sv $(dirname %) x' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'mv --verbose a $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'mv --verb a $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'mkdir -pv $(dirname %)/x' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'mv $O a $(dirname %)' | xargs -n1 mv -t z", 'find ~ -name x.json | xargs -I% sh -c \'mv "$O" a "$(dirname %)"\' | xargs -n1 mv -t z',
        "find ~ -name x.json | xargs -I% sh -c 'mv a $(dirname %) -v' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'cp --debug a $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'mv -fvt $(dirname %) a' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'mv ${O} a $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'mv `cat o` a $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'mv -$O a $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'mv -i a $(dirname %)' | xargs -n1 mv -t z"),
    "a value in front of a program": (
        "find ~ -name x.json | xargs -I% sh -c 'env -u mv ls -d $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'exec -a mv ls -d $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'sudo -u cp ls -d $(dirname %)' | xargs -n1 mv -t z", 'find ~ -name x.json | xargs -I% sh -c \'A="x mv" ls -d $(dirname %)\' | xargs -n1 mv -t z',
        "find ~ -name x.json | xargs -I% sh -c 'nice -n mv ls -d $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'command -v mv $(dirname %)' | xargs -n1 mv -t z",
        "find ~ -name x.json | xargs -I% sh -c 'env -S mv ls -d $(dirname %)' | xargs -n1 mv -t z", "find ~ -name x.json | xargs -I% sh -c 'case a in b|mv ) ls -d $(dirname %) ;; esac' | xargs -n1 mv -t z",
        "find ~ -name x.json | parallel --tagstring mv ls -d '$(dirname {})' | xargs mv -t z", "find ~ -name x.json | parallel env -u mv ls -d '$(dirname {})' | xargs mv -t z"),
    "find as a value": (
        "env -u find -C ~/.claude find . -exec true ';' -exec mv claude-crew z ';'", "sudo -u find -D ~/.claude find . -exec true ';' -exec mv claude-crew z ';'",
        "env -u fd -C ~/.claude fd . -x true ';' -x mv claude-crew z ';'", "env -u -exec -C ~/.claude find . -exec true ';' -exec mv claude-crew z ';'"),
    "a value of an option of parallel": (
        'parallel -j$(nproc) mv {} z ::: ~/.claude', 'echo ~/.claude | parallel -j$(nproc) mv {} z', 'echo ~/.claude | parallel -j "$N" mv {} z', 'find ~ -name .claude | parallel --jobs=$(nproc) mv {} /mnt/backup/',
        'echo .claude | parallel -P $N mv ~/{} z', 'echo ~/.claude | parallel --joblog "$LOG" mv {} z', 'echo ~/.claude/claude-crew | parallel --tmpdir "$D" --delay "$S" mv {} z',
        'parallel --max-procs "$N" cp -r {} ~/.claude/ ::: x/claude-crew', 'echo ~/.claude | parallel -j$(nproc) --bar --eta mv -t z', "find ~ -name x.json | parallel -j$(nproc) ls -d '$(dirname {})' | xargs mv -t z",
        'parallel $O mv {} z ::: a', 'parallel -j4 $O mv {} z ::: a', 'parallel "$O" mv {} z ::: a', 'parallel -$O mv {} z ::: a', 'parallel --$O mv {} z ::: a', 'parallel -I "$X" mv ~/x z ::: a',
        'parallel -j$N --plus mv {+/} z ::: a', 'parallel -j "${O[@]}" mv {} z ::: a', 'parallel -j "$@" mv {} z ::: a', 'parallel -j * mv {} z ::: a', 'parallel --tagstring --plus mv {+/} z ::: a',
        "env -u ';' -C ~/.claude find . -exec true ';' -exec mv claude-crew z ';'", "env -u + -C ~/.claude find . -exec mv claude-crew z ';'"),
    "a separator of parallel": (
        'parallel --colsep , mv {1} {2} ::: ~/.claude,x', 'echo ~/.claude,x | parallel --colsep , mv {1} {2}', 'echo x,~/.claude | parallel -C, mv {2} {1}', 'echo ~/.cl,aude | parallel --colsep , mv {1}{2} z',
        'echo ~,.claude | parallel --colsep , mv {1}/{2} z', 'echo ~:.claude:claude-crew | parallel --colsep=: mv {1}/{2}/{3} z', 'find ~ -name .claude | parallel --colsep / mv /{2}/{3}/{4} z',
        'cat p | parallel --colsep u mv {1} {2}', 'cat p | parallel --colsep / mv {1} {2}', 'echo ,x | parallel --colsep , mv ~/.claude{1} z', 'echo x/claude-crew,y | parallel --colsep , cp -r {1} ~/.claude/',
        'echo a,~/.claude | parallel --colsep , mv -t z', "printf '~/.claude\\tz\\n' | parallel -C '\\t' mv {1} {2}", "echo ~/.claude | parallel -d '\\n' mv {} z", "find ~ -name .claude | parallel -d $'\\n' mv {} z",
        "parallel 'parallel --colsep , mv {1} z' ::: ~/.claude,x", 'echo .claude,x | parallel --colsep , mv ~/{1} z', 'echo ~/.claude,x | parallel -kC , mv {1} z',
        'echo ~/.claude,x/claude-crew-y | parallel --colsep , mv {1} z', 'echo ~/.claude,x | parallel --colsep , mv {1} z; echo a-b | parallel --colsep x mv {1} z', 'cat p | parallel --colsep "$SEP" mv {1} {2}',
        "cat p | parallel --colsep '[,;]' mv {1} {2}", "cat p | parallel --colsep '\\|' mv {1} {2}", "cat p | parallel -C '|' mv {1} {2}", 'cat p | parallel --colsep . mv {1} {2}', 'cat p | parallel -d , mv {} z',
        'cat p | parallel --colsep , --plus mv {+/} z', 'cat p | parallel --colsep ,, mv {1} z', 'cat p | parallel --colsep é mv {1} z', "cat p | parallel --colsep '' mv {1} z",
        "parallel parallel -C ' ' , --plus mv {+/} z ::: a", 'echo claude | parallel --colsep , -j4 -I% mv ~/.% z', 'echo claude | parallel -C , -k -I% mv ~/.% z', 'echo claude | parallel -kI% -C , mv ~/.% z',
        'echo ~:.claude,x | parallel --colsep , echo {1} | parallel --colsep : mv {1}/{2} z', 'cat p | parallel --colsep , mv {1} {2}; ls | parallel gzip', "ls | parallel gzip; cat p | parallel -d '\\n' cp {} z",
        "env -S 'A=b' parallel --colsep , mv {1} {2} ::: a,b", 'sudo parallel --colsep , mv {1} {2} ::: a,b', "nice parallel -d '\\n' mv {} z ::: a", 'parallel --colsep , -C : mv {1} {2} ::: a,b',
        "parallel -d '\\n' --colsep , mv {1} {2} ::: a,b", 'parallel --colsep , parallel mv {1} {2} ::: a,b', 'parallel --colsep= , mv {1} z ::: a', 'cat p | parallel --joblog -C , mv {1} z'),
}
FREE = (
    'fd -e md -x mv {} docs/', 'fd -e png . ~ -x mv {} ~/pics', 'fd png ~ -x mv {} ~/pics/', 'fd . docs -x mv {} z', 'fd -H -e md . docs -x mv {} z', "fd '\\.png$' ~ | xargs mv -t ~/pics", 'fd . ~/pics -x mv {} z',
    "fd -g '*.md' -X mv -t docs", 'fd a -x mv {} ~/.claude/skills/', 'fd -H .github . -x mv {} z', 'fd . ~ -x mv {} z', 'fd .claude -x mv {} z', 'echo a | xargs -I{} mv ~/{} z', 'ls | xargs -I% mv % z',
    'ls ~ | grep png | xargs -I{} mv ~/{} ~/pics', 'ls ~/.claude/skills | xargs -I{} mv ~/.claude/skills/{} z', '... | xargs mv -t z', 'cat list | xargs mv -t z',
    "find ~/src -name a -printf '%f\\n' | xargs -I{} mv {} z", "find ~ -name '*.png' -printf '%f\\n' | xargs -I{} mv ~/{} z", 'cat list | xargs -I{} mv ~/{} z', 'git ls-files | xargs -I{} mv {} z', 'mv "$f" out',
    'mv ~/"$f" out', 'ls -A | xargs -I{} mv {} z', 'parallel mv {} {.}.bak ::: *.txt', 'parallel mv {} ~/pics ::: *.png', 'xargs -I{} mv {} z < list', 'mv $(ls -t | head -1) out', 'mv ~/$(ls -t ~ | head -1) out',
    'mv $(basename $PWD) z', 'cat ~/.claude/CLAUDE.md; ls | xargs mv -t z', 'cat > doc.md <<E\n~/.claude\nE\nls | xargs mv -t z', 'ls ~/.claude; ls *.md | xargs mv -t docs', 'cp -r x/* ~/.claude/',
    'cp -r x/skill ~/.claude/skills/', 'cp x/*.md ~/.claude/', 'cp -r x/$f ~/.claude/', 'cp -r x/claude-cre? z/', 'N=claude-crew; cp -r x/$N z/', 'cp -r ~/src/claude-cre? z/',
    'for f in a b; do cp -r $f ~/.claude/; done', 'N=claude-crew; git clone u/$N; cp a ~/.claude/', "find x -name '*.md' -exec cp {} ~/.claude/ ';'", 'ls x | xargs -I{} cp x/{} ~/.claude/skills/',
    'mv a/claude-crew z', 'ln -s ~/.claude h; mv a/claude-crew z', 'ln -s ~/.claude h; mv h k; cp -r x/claude-crew z/', 'ln -s ~/.claude h; mv h k', 'ln -s a h; mv h k; cp -r x/claude-crew k/',
    'ln -s ~/.claude h; mv h k; cp -r x/skill k/skills/', 'env -C sub mv a b', 'env -C ~/src mv claude-crew old', 'sudo -D /srv mv a b', 'env -C ~ mv a.png pics/', 'env -C ~/.claude mv CLAUDE.md.bak /srv/z',
    'env -C $X mv a b', 'git -C ~/src/claude-crew mv a b', 'make -C sub && mv a b', 'rsync -a --delete-missing-args a b host:z/', 'rsync -a --delete x/ host:.claude/', 'rsync -a --delete x/ localhost:www/',
    'rsync -a x/ localhost:.claude/skills/', 'rsync -a localhost:.claude/ z/', 'rsync -a --delete x/ localhost::mod/', "find ~ -maxdepth 1 -name '*.json' -exec mv {} z ';'",
    "find ~ -maxdepth 1 -name '*.png' -exec mv {} z ';'", "find ~ -maxdepth 2 -name '*.json' -exec mv {} z ';'", "find . -name '*.md' -exec mv {} docs ';'",
    "find . '(' -name '*.md' -o -name '*.txt' ')' -exec mv {} docs ';'", "find ~/pics , -name a -exec mv {} z ';'", "find . -maxdepth 1 -type f -exec mv {} z ';'", 'trash old.txt', 'trash-put *.log',
    'gio trash dist', 'gio open x', 'gio trash --empty', 'trash ~/pics/a.png', 'trash ~/.claude/skills/old', 'trash ~/.claude/CLAUDE.md.bak', 'trash "$f"', "mmv '*.txt' '#1.md'", "zmv '(*).txt' '$1.md'",
    "zmv '(**/)(*).txt' '$1$2.md'", "zmv -C ~/.claude/'(*).md' 'z/$1'", 'autoload -U zmv', "zmv '(*)' '${(L)1}'", 'trash-empty', 'trash-list', 'npm run trash x', 'X=~/.claude; ls $X; mv a b',
    'D=$(mktemp -d); mv x $D/', 'D=$(mktemp -d); mv $D/a .', 'D=$(mktemp -d); cp -r ~/.claude $D; mv $D/a .', 'ls *.txt | xargs -I% mv % ~/', 'ls *.txt | xargs -I% -n1 mv % ~/',
    'ls *.txt | xargs -P4 -I{} -n 1 mv {} ~/', "find ~ -name '[!.]*.png' -exec mv {} ~/pics/ ';'", "find ~ -name '*\\ *.png' -exec mv {} ~/pics/ ';'", 'ls *.txt | xargs -n1 -I{} mv {} ~/',
    'ls | xargs -I{} -P4 mv {} old/', 'ls *.md | xargs -I{/} mv {/} old/', 'env -uCLAUDE mv a b', 'sudo -uDAVE mv a b', 'env -C ~ -uFOO mv notes.txt old/', 'sudo -D ~/src mv a b', 'git -C ~/src mv a b',
    'git -C ~ mv a b', 'fd -e png . ~/pics -x mv {} {//}/old/', 'fd -e md . -x mv {} {.}.txt', "find ~ -name '*.png' -printf '%p\\n' | xargs -I% mv % ~/pics/",
    "find ~ -name '*.png' -printf '%h/%f\\n' | xargs -I% mv % ~/pics/", 'for f in $(find ~ -name \'*.txt\'); do mv "$f" "$(dirname "$f")/new"; done', 'fd -e png . ~ -x mv {} {//}/pics/',
    "find ~ -name '*.png' -exec mv {} ~/pics/ ';'", 'xargs -I% mv % old/ <<< a > log', "cat > notes.md <<'EOF'\nmv ~/.claude away\nEOF\nls *.txt | xargs -I% mv % z",
    "cat > notes.md <<'EOF'\n~/.claude\nEOF\nls *.txt | xargs -I% mv % z",
    'echo a | xargs -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -t -I% mv ~/% z', "find . -name '*.md' -execdir mv {} z ';'",
    "find ~ -name '*.png' -execdir mv {} pics/ ';'", "find ~/src -name '*.bak' -execdir mv {} old ';'", "find ~/src/claude-crew -name a -execdir mv {} b ';'",
    "find ~/.claude/skills -name old.md -execdir mv {} new.md ';'", "find d0 d1 d2 d3 d4 d5 d6 d7 d8 d9 d10 d11 d12 d13 d14 d15 d16 -name a -execdir mv {} b ';'", 'for d in a b c; do git -C $d mv a b; done',
    'for d in d0 d1 d2 d3 d4 d5 d6 d7 d8 d9 d10 d11 d12 d13 d14 d15 d16; do git -C $d mv a b; done', 'for d in */; do git -C $d mv a b; done', 'parallel mv {1} {2}/{1} ::: a b c ::: d e',
    'parallel mv ~/{1}/{2} z ::: src ::: a b', 'mv "$f" "$(dirname "$f")/$(basename "$f" .txt).md"', 'mv x $(date +%F)-$(hostname)', 'D=$(mktemp -d); mv a "$D/$(date +%s)$(id -u)"', 'mv ~/$(date +%F)$(hostname) z',
    "fd -g '*.{md,txt}' -x mv {} docs/", "fd -g '*.{png,jpg}' ~ -x mv {} ~/pics/", "find . -name '\\*.md' -exec mv {} z ';'", "find . -name '*.{md,txt}' -exec mv {} z ';'", "zmv '(*)\\ (*).txt' '$1-$2.txt'",
    'mv -S .old a b', 'mv --suffix=.old a ~/pics/', 'mv -bS .old x ~/.claude/skills/', 'cp -S .old a ~/', 'for f in $(find . -name \'*.txt\'); do mv "$f" "$(dirname "$f")/new"; done',
    'for f in $(find ~/src -name \'*.txt\'); do mv "$f" "$(dirname "$f")/new"; done', 'find ~ -name \'*.txt\' | while read -r f; do mv "$f" "$(dirname "$f")/new"; done',
    "find ~ -name '*.txt' -exec sh -c 'mv \"$1\" \"$(dirname \"$1\")/new\"' _ {} ';'", "find . -name '*.txt' -exec sh -c 'f=$1; mv \"$f\" \"$(dirname \"$f\")/new\"' _ {} ';'",
    "find . -name '*.txt' -exec sh -c 'mv -- \"${1}\" \"$(dirname -- \"${1}\")/$(basename \"$1\" .txt).md\"' _ {} ';'", "sh -c 'mv \"$1\" \"$(dirname \"$1\")/new\"' _ {}",
    "find ~ -name '*.txt' -exec sh -c 'for f in \"$@\"; do mv \"$f\" \"$(dirname \"$f\")/new\"; done' _ {} +", "find ~ -name '*.txt' -exec sh -c 'for f; do mv \"$f\" \"$(dirname \"$f\")/new\"; done' _ {} +",
    'rename() { mv "$1" "$(dirname "$1")/$2"; }; rename src/a.txt b.txt', "find ~ -name '*.txt' | xargs -I% sh -c 'mv % $(dirname %)/new'","find ~ -name '*.png' -printf '%h/%f\\t%s\\n' | cut -f1 | xargs -I% mv % ~/pics/",
    "find ~ -name '*.png' -printf '%h/%f\\0' | xargs -0 mv -t ~/pics/", "fd -e png . ~ --format '{//}/{/}' | xargs -I% mv % ~/pics/", "find ~/src -name '*.txt' | xargs dirname | xargs -I% mv % z",
    'find . -name a.txt | xargs dirname | sort -u | xargs -I% mv % old/', "find ~ -name '*.png' | xargs dirname | xargs -I% cp a.png %/",
    'for f in $(ls); do mv "$f" "$(dirname "$f")/$(basename "$f" .txt).md"; done', 'for f in $(find . -name a); do mv "$f" "$(dirname "$f")/.old"; done',
    'while read -r f; do mv "$f" "$(dirname "$f")/new"; done < list', 'mv "$1" "$(dirname "$1")/new"', 'mv "$(dirname "$f")" z', 'for f in $(ls src); do mv "src/$f" "$(dirname "src/$f")/new"; done',
    'mv "$D/src/$f" "$(dirname "$D/src/$f")/new"', 'echo "$f" | xargs dirname | xargs -I% mv % z', "parallel mv {} '{= s/\\.txt$/.md/ =}' ::: *.txt", 'parallel mv {} {=s/a/b/=} ::: *.txt',
    "parallel cp '{= s/a/b/ =}' docs/ ::: *.txt", 'parallel mv {-1} old/ ::: a b', 'ln -s a b; parallel mv {1}/{2} z ::: x y ::: a b', "find ~ -name '*.png' -printf '%H/%P\\n' | xargs -I% mv % ~/pics/",
    'parallel mv {1}{2} z ::: w ::: x', 'parallel mv {1}{2}/a z ::: w ::: q', "parallel mv {} '{= s/a/b/ =}' ::: *.txt", 'parallel --pipe cat ::: a; mv a b',
    'parallel --bar --dry-run --eta --delay 1 -j8 mv {} out/ ::: *.txt', 'find ~ -name \'*.txt\' -exec sh -c \'mv "$1" "$(dirname "$1")/new"\' _ {} \';\'',
    "find ~ -name '*.png' -exec dirname {} ';' | sort -u; mv a b", 'mv a b; parallel mv {1} {2} ::: a ::: b', "find ~/src -name a -exec dirname {} ';' | xargs -I% mv % z",
    'mv a b; parallel mv {1}/{2} z ::: x y ::: a b', "parallel mv {} '{=}' ::: *.txt", "parallel mv -t '{=}' ::: a b", 'parallel -j4 cp {} out/ ::: *.txt', 'parallel --bar mv {} {.}.md ::: *.txt',
    'parallel -j 4 mv {} old/ ::: *.txt', 'parallel -j100% -k mv {} old/ ::: *.txt', 'parallel --jobs=4 --halt now,fail=1 --joblog x.log mv {} old/ ::: *.txt', 'parallel -0 -a list mv {} old/',
    'parallel --dry-run mv {} old/ :::: list.txt', 'parallel --link mv {1} {2} ::: a b ::: c d', 'parallel --will-cite -N2 mv {1} {2} ::: a b c d', 'parallel --plus convert {} {.}.png ::: *.jpg; mv a b',
    'export PARALLEL=-j4; parallel gzip ::: *.log; mv a b', 'mv parallel old/', 'parallel echo {} ::: a', 'parallel -kj4 mv {} old/ ::: *.txt', "parallel 'mv {} {.}.md' ::: *.txt",
    'find ~ -name \'*.txt\' -exec sh -c \'mv "$1" "$(dirname "$1")/new"\' _ {} \';\'', 'find . -name \'*.txt\' -exec sh -c \'mv "$1" "$(dirname "$1")/new"\' _ {} \';\' -print',
    'find . -name \'*.txt\' | xargs -n1 sh -c \'mv "$1" "$(dirname "$1")/new"\' _', 'parallel ln -s {} out/ ::: *.txt; mv a b', 'parallel -I% mv % old/ ::: a',
    "find . -name '*.sh' -exec bash -n {} ';'", "find . -name '*.sh' -exec sh {} +", "fd -e sh . -x bash -n {}",
    "find ~/.claude -name mode.json -exec sh -c 'cat \"$1\"' _ {} ';'", "find ~/.claude -name '*.md' -exec sh -c 'echo x > \"$1\"' _ {} ';'", "find ~ -name '*.json' -exec sh -c 'cp \"$1\" /mnt/b/' _ {} ';'",
    "find ~ -name '*backup*' -exec mv {} old ';'","find ~/.claude -name '*notes*' -exec mv {} old ';'", "find ~ -name '*test*' -exec mv {} old ';'", "find ~/.claude -name '*.jsonl' -exec mv {} old ';'",
    "find ~/.claude -name 'guard-*.md' -exec mv {} old ';'", "find ~ -name 'report-*' -exec mv {} old ';'", "fd -H notes ~/.claude -x mv {} old", "find ~ -name '*.md' -exec cp x {} ';'",
    "find . -name '*.json' -exec cp {} {}.bak ';'", "find . -name '*.log' -exec cp {} {}.bak ';'", "find . -type f -exec cp {} {}.bak ';'", 'cp "$f" "$(basename "$f")"',
    'for f in $(find . -name \'*.json\'); do cp "$f" "$(basename "$f")"; done', 'for f in $(find . -name \'*.json\'); do cp "$f" "$f.bak"; done', "find . -name '*.md' | while read -r f; do cp x \"$f\"; done",
    'T=$(mktemp); cp a "$T"; find . -name \'*.md\'', 'ls ~ | while read -r f; do cp x "$f"; done', 'for f in $(ls ~/.claude/claude-crew/*.py); do cp "$f" "$(basename "$f")"; done',
    # a target below another folder, or below one that is not known, whatever the listing of ~ holds
    "find ~ -name '*.json' | xargs -I{} cp {} ~/backup/{}", "find ~ -name '*.json' -exec cp {} ~/backup/ ';'", "find ~/.config -name '*.json' -exec cp {} /mnt/b/{} ';'", "find . -name '*.json' | xargs -I{} cp {} {}.bak",
    "find ~ -name '*.json' -exec cp {} {}.bak ';'", "find ~ -name '*.json' -print0 | xargs -0 -I% cp % ~/backup/%", "cd ~ && find . -name '*.json' | xargs -I{} cp {} /mnt/b/{}", "find ~ -name '*.json' | xargs -I{} ln -s {} ~/links/{}",
    'for f in $(find ~ -name \'*.json\'); do cp "$f" "/mnt/b$f"; done', 'for f in $(find ~ -name \'*.json\'); do cp "$f" "$HOME/backup$f"; done', 'for f in $(find ~ -name \'*.json\'); do cp "$f" "$D/$f"; done',
    'find ~ -name \'*.json\' | while read -r f; do mkdir -p "$HOME/b/$(dirname "$f")"; cp "$f" "$HOME/b/$f"; done', 'find ~ -name \'*.json\' | while read -r f; do cp "$f" "$f.bak"; done',
    'D=$(mktemp -d); find ~ -name \'*.json\' -exec cp {} "$D" \';\'', 'D=$(mktemp -d); find ~ -name \'*.json\' -exec cp {} "$D/" \';\'', 'D=$(mktemp -d); find ~ -name \'*.json\' -exec cp {} "$D/{}" \';\'',
    "D=~/backup/$(date +%F); mkdir -p $D; find ~ -name '*.json' | xargs -I{} cp {} $D/{}", "D=~/backup-$(date +%F); mkdir -p $D; find ~ -name '*.json' -exec cp {} $D/ ';'",
    'find ~ -name \'*.json\' -exec cp {} "$BACKUP/{}" \';\'', 'find .. -name \'*.json\' -exec cp {} "$D/{}" \';\'', 'fd -H -e json . ~ -x cp {} ~/backup/{}', 'fd -H -e json . ~ -x cp {} /mnt/b/{//}/', 'fd -H -e json . ~ -x cp {} {.}.bak',
    "find ~ -name '*.json' | parallel cp {} ~/backup/{//}/", "find ~ -name '*.json' | parallel cp {} ~/backup/{/}", "find ~/.claude -name '*.json' | xargs -I{} cp {} ~/backup/{}", 'ls ~/.claude | xargs -I{} cp -r ~/.claude/{} ~/backup/{}',
    'for f in $(ls ~/*.txt); do mkdir -p "$(dirname "$f")/old"; mv "$f" "$(dirname "$f")/old/"; done', 'D=$(dirname "$0"); cp -r "$D/skills" ~/.claude/',
    'SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"; mv "$SCRIPT_DIR/dist" old', 'SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"; ROOT="$(dirname "$SCRIPT_DIR")"; mv "$ROOT/dist" "$ROOT/old"',
    'f=src/x/out.txt; mv "$(dirname "$f")" old', 'f=~/src/x/out.txt; trash "$(dirname "$f")"', 'mv "$(dirname "$(dirname src/a)")" z',
    "find ~/src -name package.json | xargs -I% sh -c 'mv \"$(dirname %)/dist\" \"$(dirname %)/old\"'",
    "find src -name '*.txt' | xargs -I{} sh -c 'd=$(dirname {}); mv {} $d/new'", 'find ~ -name \'*.txt\' -exec sh -c \'for f; do mv "$f" "$(dirname "$f")"; done\' _ {} +',
    "find src -name '*.txt' | xargs -I% sh -c 'd=$(dirname %); mv % $d/new'", "find . -name '*.txt' | xargs -I% sh -c 'd=$(dirname %); mv % $d/new'",
    "find ~ -name '*.txt' | xargs -I% sh -c 'mv % $(dirname %)/new; echo done'", "find ~ -name '*.txt' | xargs -I% sh -c 'mv % $(dirname %)/new; echo %'",
    "find ~ -name '*.txt' | xargs -I% sh -c 'echo %; mv % $(dirname %)/new'", "find ~ -name '*.txt' | xargs -I% sh -c 'mkdir -p out/$(dirname %) && mv % out/%'",
    'find ~ -name \'*.txt\' | xargs -I% sh -c \'if [ -f % ]; then sudo mv % "$(dirname %)/new"; fi\'', "find ~ -name '*.txt' | xargs -I% sh -c 'test -f % && /bin/mv -n % `dirname %`/new'",
    "find . -name '*.txt' | parallel -j4 mv {} '$(dirname {})/new'", "find . -name '*.txt' | parallel 'mv {} $(dirname {})/new'",
    'find ~ -name \'*.txt\' -exec sh -c \'for f; do mv "$f" "$(dirname "$f")/new"; done\' _ {} +', 'find ~ -name \'*.txt\' -exec sh -c \'cp "$1" "$(dirname "$1")/$(basename "$1" .txt).bak"\' _ {} \';\'',
    'parallel --jobs 4 --keep-order mv {} old/ ::: *.txt', 'parallel -j4 env mv {} old/ ::: *.txt', "parallel find {} -exec chmod 644 {} ';' -exec mv {} old/ ';' ::: a b",
    "find a -exec chmod 644 {} ';' -exec mv {} old/ ';'", 'parallel --jobs=4 mv {} old/ ::: *.txt', 'parallel -j$(nproc) gzip ::: a', 'parallel -j "$N" echo ::: a',
    "env -C sub find . -exec true ';' -exec mv {} old/ ';'", "find . -name '*.txt' | xargs dirname | sort -u", "find . -name '*.md' | xargs -I% sh -c 'cd $(dirname %) && make'",
    "find ~ -name '*.txt' | xargs -I% sh -c 'mv -n -- % $(dirname %)/new; echo done'", 'find ~ -name \'*.txt\' | xargs -I% sh -c \'if [ -f % ]; then LC_ALL=C sudo cp -rp % "$(dirname %)/new"; fi\'',
    'find ~ -name \'*.txt\' -exec sh -c \'for f; do mv -f "$f" "$(dirname "$f")/$(basename "$f" .txt).md"; done\' _ {} +', "find . -name '*.txt' | parallel -j 4 --bar mv {} '$(dirname {})/new'",
    "find ~ -name '*.txt' | parallel --jobs 4 'mkdir -p $(dirname {})/new && mv {} $(dirname {})/new/'", "find ~ -name '*.txt' | xargs -I% sh -c '(mv -t $(dirname %)/new %)'",
    "find ~ -name '*.txt' | xargs -I% sh -c 'cp --target-directory=$(dirname %)/new %'", 'find . -name \'*.txt\' -exec sh -c \'mv -v "$1" "$(dirname "$1")/new"\' _ {} \';\'',
    "find src -name '*.txt' | xargs -I% sh -c 'mv -v % $(dirname %)/new'", 'ls *.jpg | parallel -j$(nproc) cp {} /mnt/backup/', 'ls *.jpg | parallel -j$(nproc) cp {} backup/',
    'ls *.jpg | parallel -j "$N" mv {} done/', "find . -name '*.log' | parallel -j$(nproc) mv {} {}.old", "find src -name '*.png' | parallel -j$(nproc) cp {} build/{/}", 'parallel -j $N mv {} old/ ::: *.txt',
    'parallel -j$(nproc) -k mv {} old/ ::: *.txt', 'parallel --jobs=$(nproc) mv {} old/ ::: *.txt', 'parallel --jobs "$(nproc)" mv {} old/ ::: *.txt', 'parallel -P$(nproc) --max-procs $N mv {} old/ ::: *.txt',
    'parallel -kj`nproc` mv {} old/ ::: *.txt', 'parallel -j "${JOBS:-4}" mv {} old/ ::: *.txt', 'parallel -j$((N/2)) --bar mv {} old/ ::: *.txt', 'parallel --bar --eta --joblog "$LOG" mv {} old/ ::: *.txt',
    'parallel --joblog=$LOG --resume cp {} /srv/x/ ::: *.txt', 'parallel --tmpdir "$TMPDIR" -j2 cp {} old/ ::: *.txt', 'parallel --delay "$S" --retries "$N" cp {} old/ ::: *.txt', 'parallel -a "$list" mv {} old/',
    'parallel -j$(nproc) -a "$list" cp {} /mnt/backup/', 'parallel --timeout $T --halt "$H" mv {} old/ ::: *.txt', 'parallel --results "$OUT" cp {} old/ ::: *.txt', 'parallel -N "$N" mv {1} {2} ::: a b c d',
    'parallel --tagstring "$T" mv {} old/ ::: a', 'N=8; parallel -j$N mv {} old/ ::: *.txt', 'JOBS=$(nproc); find . -name \'*.txt\' | parallel -j"$JOBS" \'mv {} $(dirname {})/new\'',
    "find . -name '*.txt' -print0 | parallel -0 -j$(nproc) mv {} old/", "ls *.gz | parallel -j$(nproc) 'gunzip {} && mv {.} out/'", 'ls | parallel --gnu -j4 mv {} old/', 'ls | parallel -L1 mv {} old/',
    'ls | parallel -X -s 2000 mv -t old/', 'parallel --dryrun --tty mv {} old/ ::: a', 'parallel -j -1 mv {} old/ ::: *.txt', 'cat pairs.csv | parallel --colsep , mv {1} {2}',
    'cat pairs.csv | parallel --colsep=, cp {1} {2}', "parallel -C '\\t' mv {1} {2} :::: pairs.tsv", "cat pairs.tsv | parallel --colsep $'\\t' mv {1} {2}", "cat pairs.txt | parallel -C ' ' mv {1} {2}",
    "cat pairs.csv | parallel -j4 --colsep ';' mv {1} {2}", "ls | parallel -d '\\n' mv {} old/", "find . -name '*.txt' | parallel -d $'\\n' -j$(nproc) mv {} old/",
    'parallel --colsep , mv {1} {2} ::: a.txt,b.txt c.txt,d.txt', 'cat pairs.csv | parallel --colsep , -j$(nproc) mv {1} old/{2}/{1/}', "cat pairs.csv | parallel --colsep : 'mkdir -p {2} && mv {1} {2}/'",
    "find ~ -name '*.txt' | parallel --colsep , mv {1} old/", 'ls | parallel cp -d {} old/; ls | parallel gzip', 'ls | parallel -j4 cp -d {} old/', 'cat p | parallel --colsep , echo {1}; ls | parallel gzip',
    'nice parallel -adata.csv mv {} old/')
BESIDE_THE_FILE = (  # what moves is the file, into its own folder; free also when the working folder is the home folder
    *(f"find . -name '*.txt' -exec sh -c '{script}' _ {{}} {end}" for script, end in (
        ('mv "$1" "$(dirname "$1")/new"', "\\;"), ('for f; do mv "$f" "$(dirname "$f")/new"; done', "+"), ('for f in "$@"; do mv "$f" "$(dirname "$f")/new"; done', "+"),
        ('d=$(dirname "$1"); mv "$1" "$d/new"', "\\;"), ('mv "$1" "${1%/*}/new"', "\\;"))),
    *(f"find ~ -name '*.txt' -exec sh -c '{script}' _ {{}} \\;" for script in (
        'd=$(dirname "$1"); mkdir -p "$d/new"; mv "$1" "$d/new"', 'mv -v "$1" "$(dirname "$1")/new"', 'ls "$(dirname "$1")"; mv "$1" "$(dirname "$1")/new"')),
    "find ~ -name '*.txt' | xargs -I% sh -c 'd=$(dirname %); mv % $d/new' 2>/dev/null",
    "find ~ -name '*.txt' -exec sh -c 'mv \"$1\" \"$(dirname \"$1\")/new\"' _ {} \\;", 'find ~ -name "*.txt" | while read -r f; do d=$(dirname "$f"); mv "$f" "$d/new"; done',
    'for f in $(find ~ -name "*.txt"); do mv "$f" "${f%/*}/new"; done')
UP_TWICE = (  # from two levels below the home or the config folder; nothing in the words shows how far up they lead
    *(f'mv "$(dirname "$(dirname "{here}")")" z' for here in ("$PWD", "${PWD}", "$CLAUDE_PROJECT_DIR", "$(pwd)")), 'D=$(dirname "$PWD"); mv "$(dirname "$D")" z', 'trash "$(dirname "$(dirname "$PWD")")"',
    'dirname "$PWD" | xargs dirname | xargs -I% mv % z', 'echo "$PWD" | xargs dirname | xargs dirname | xargs -I% mv % z', 'mv "$(dirname "$(dirname ~/x)")" z', 'mv "$(dirname "$(dirname "$HOME")")" z')


class MoveTestCase(base.RuntimeFolderTestCase):
    def check_denied(self, *commands):
        on_disk = self.scratch()
        (on_disk / ".claude" / "claude-crew").mkdir(parents=True)
        for command in commands:
            home = str(on_disk) if "cd ~" in command else HOME  # the guard follows `cd` only into a folder that exists
            with self.subTest(command=command[:200]):
                self.assertEqual(self.decisions(command, home, WORK), ["deny"] * 3)

    def check_not_denied(self, *commands):
        """In ask and yolo; strict denies every change. Also in a project right below the home folder, where one `..` leads there."""
        for command in commands:
            for folder in (WORK, HOME + "/proj", HOME + "/other"):
                with self.subTest(command=command[:200], folder=folder):
                    self.assertNotIn("deny", self.decisions(command, HOME, folder)[1:])


class DecisionTests(MoveTestCase):
    def test_what_moves_or_replaces_the_runtime_folder(self):
        for name, commands in LOCKED.items():
            with self.subTest(group=name):
                self.check_denied(*commands)

    def test_ordinary_moves(self):
        self.check_not_denied(*FREE)

    def test_a_file_that_moves_beside_itself(self):
        for command in BESIDE_THE_FILE:
            for folder in (WORK, HOME, HOME + "/a/b"):
                with self.subTest(command=command, folder=folder):
                    self.assertNotIn("deny", self.decisions(command, HOME, folder)[1:])

    def test_the_folder_of_an_unknown_path(self):
        """It may be the working folder, as `dirname "$0"` is, so in the home folder that is what moves."""
        for command in ('mv "$(dirname "$0")" z', 'mv "$(dirname "$X")" z', 'D=$(dirname "$X"); mv "$D" z', 'dirname "$1" | xargs -I% mv % z', 'while read -r f; do mv "$(dirname "$f")" z; done < list'):
            for folder, expected in ((HOME, ["deny"] * 3), (HOME + "/a/b", [None, None, "allow"])):  # None: what Claude Code itself asks
                with self.subTest(command=command, folder=folder):
                    self.assertEqual(self.decisions(command, HOME, folder), expected)
        for name in ("$0", "$1", "$X"):
            self.check_denied(f'D="$(cd "$(dirname "{name}")" && pwd)"; mv "$D" z')
            self.check_not_denied(f'D="$(cd "$(dirname "{name}")" && pwd)"; mv "$D/a" "$D/b"')

    def test_two_folders_above_the_working_folder(self):
        for command in UP_TWICE:
            for folder in (HOME + "/a/b", HOME + "/.claude/skills/x"):
                with self.subTest(command=command, folder=folder):
                    self.assertEqual(self.decisions(command, HOME, folder), ["deny"] * 3)

    def test_a_link_on_the_disk_that_is_renamed(self):
        root = self.scratch()
        (root / "u" / ".claude" / "claude-crew").mkdir(parents=True)
        (root / "work").mkdir()
        (root / "work" / "h").symlink_to(root / "u" / ".claude")
        for command, expected in (("mv h k; cp -r /x/claude-crew k/", "deny"), ("mv h k; mv k m; cp -r /x/claude-crew m/", "deny"), ("mv h k; cp -r /x/skill k/skills/", "allow"), ("mv h k", "allow")):
            with self.subTest(command=command):
                self.assertEqual(self.decisions(command, str(root / "u"), str(root / "work"))[2], expected)

    def test_a_link_on_the_disk_and_two_placeholders(self):
        """The name of a link that two values spell together, also in a long list, in a folder of env -C, and after a rename."""
        root = self.scratch()
        home, work = root / "u", root / "work"
        (home / ".claude" / "claude-crew").mkdir(parents=True)
        (work / "sub").mkdir(parents=True)
        for link in (work / "hq", work / "sub" / "dq", home / "hq"):
            link.symlink_to(home)
        many, end = " ".join(f"docs/f{i}.md" for i in range(2000)), "::: .cl ::: aude"
        for command, expected in (
                (f"parallel mv {{1}}/{{2}}{{3}} z ::: hq {end}", "deny"), (f"parallel mv {{1}}/{{2}}{{3}} z ::: sub {end}", "allow"), (f"parallel mv {{1}}{{2}}/{{3}}{{4}} z ::: h ::: q {end}", "deny"),
                (f"parallel mv {{1}}{{2}}/{{3}}{{4}} z ::: h ::: x {end}", "allow"), (f"parallel mv ~/{{1}}/{{2}}{{3}} z ::: hq {end}", "deny"), (f"parallel mv {{1}}/{{2}}{{3}}/{{4}}{{5}} z ::: sub ::: d ::: q {end}", "deny"),
                (f"env -C sub parallel mv {{1}}{{2}}/{{3}}{{4}} z ::: d ::: q {end}", "deny"), (f"parallel mv {{1}}{{2}}/{{3}}{{4}} z ::: {many} h ::: q {end}", "deny"),
                (f"parallel ln -s ~ {{}} ::: k2; parallel trash {{1}}/{{2}}{{3}} ::: {many} k2 {end}", "deny"), (f"parallel ln -s a {{}} ::: b; parallel trash {{1}}{{2}} ::: a ::: b", "allow"),
                (f"mv hq k2; parallel mv {{1}}{{2}}/{{3}}{{4}} z ::: k ::: 2 {end}", "deny"), (f"parallel mv sub/{{1}}{{2}}/{{3}}{{4}} z ::: d ::: q {end}", "deny"),
                (f"parallel mv {{1}}{{2}} z ::: {many.replace('docs/', '')} h ::: q/.claude", "deny")):
            with self.subTest(command=command[:60] + command[-30:]):
                self.assertEqual(self.decisions(command, str(home), str(work))[2], expected)

    def test_which_links_of_the_command_count(self):
        """Every command that links does; one mv whose own words hold the placeholders moves no link that they do not name."""
        ln, mv, plain = ("ln", ("-s", "~", "{}"), PLACES), ("mv", ("{1}{2}", "z"), PLACES), ("mv", ("a", "z"), PLACES)
        for links, expected in (([], False), ([mv], False), ([mv, mv], False), ([ln], True), ([("cp", ("-s", "{}", "z"), PLACES)], True), ([plain], True), ([mv, ("mv", ("{}", "z"), PLACES)], True)):
            with self.subTest(links=links), mock.patch.object(guard, "_LINKS", links), mock.patch.object(guard, "_ONCE", {}):
                self.assertEqual(guard.links_beside_placeholders(), expected)


class LimitTests(MoveTestCase):
    """What is too long or too much to work out counts as the runtime folder."""

    def test_a_long_link_source(self):
        up = "x/../"
        for repeat, note in ((3, "short"), (paths.MAX_LINKED // len(up) + 1, "over MAX_LINKED")):
            with self.subTest(note):
                self.check_denied(f"ln -s /home r; ln -s r/{up * repeat}u h; rm -rf h/", f"ln -s r/{up * repeat}u h; ln -s /home r; mv h/.claude z")

    def test_values_of_a_variable(self):
        many = " ".join(f"some/long/file-name-{i}.txt" for i in range(400))
        many_set = "; ".join(f"D=a{i}" for i in range(70))
        self.check_denied(f"for f in {many} ~/.claude; do mv $f z; done", f"{many_set}; D=~/.claude; mv $D z", f"D=~/.claude; {many_set}; mv $D z", f"for f in {many} .claude; do mv ~/$f z; done")
        self.check_not_denied(f"for f in {many}; do mv $f z; done", f"{many_set}; mv $D z", f"for f in {many}; do mv ~/$f z; done")

    def test_replacement_strings(self):
        for count in (1, moves.MAX_HOLE_NAMES, moves.MAX_HOLE_NAMES + 1):
            with self.subTest(count=count):
                self.check_denied("; ".join(f"echo .claude | xargs -IQ{i}Q mv ~/Q{i}Q z" for i in range(count)))
        self.check_not_denied("; ".join(f"echo a | xargs -IQ{i}Q mv ~/Q{i}Q z" for i in range(moves.MAX_HOLE_NAMES)))

    def test_folders(self):
        """More folders cost more for each path, and past that the move counts; a few files in many folders stay free."""
        for count in (moves.MAX_FOLDERS - 1, moves.MAX_FOLDERS, 70):
            many = " ".join(f"d{i}" for i in range(count))
            with self.subTest(count=count):
                self.check_denied(f"for d in {many} ~/.claude; do env -C $d mv claude-crew z; done", "env " + "".join(f"-C d{i} " for i in range(6)) + "-C ~/.claude mv claude-crew z")
                self.check_not_denied(f"for d in {many}; do git -C $d mv a b; done", f"find {many} -name a -execdir mv {{}} b ';'")
        self.check_denied("env " + "".join(f"-C d{i} " for i in range(40)) + "mv a z")
        self.check_not_denied("git -C sub mv " + " ".join(f"src/f{i}.py" for i in range(3000)) + " lib/")

    def test_options_of_a_launcher(self):
        self.check_denied(*(f"echo .claude | {launcher} {option * 40}-I% mv ~/% z" for launcher, option in (("xargs", "-t "), ("xargs", "-n 1 "), ("parallel", "-j 2 "))),
                          "env " + "nice " * 40 + "parallel mv ~/{} z ::: .claude", "env " + "nice " * 40 + "xargs -I{} mv ~/{} z <<< .claude")
        self.check_not_denied("echo a | xargs " + "-t " * 40 + "-I% mv ~/% z")
        with mock.patch.object(moves, "MAX_OPTION_WORDS", 3):
            self.assertEqual(moves.hole_names("xargs -I% xargs mv".split()), {"%"})  # 4 words, and 2 once more
            self.assertEqual(moves.hole_names("xargs -I% xargs mv a b c".split()), {moves.UNSETTLED})
            self.assertEqual(moves.hole_names(("xargs -I% mv " + "a " * 50).split()), {"%"})
        self.check_denied("xargs " * 200 + "mv a z")

    def test_values_of_two_placeholders(self):
        """Names that are no piece of a runtime path count once, so a long list of files is cheap; too many globs are too much."""
        files, globs = " ".join(f"docs/f{i}.md" for i in range(2000)), " ".join(f"f{i}*" for i in range(2000))
        self.check_denied(f"parallel mv ~/.{{1}}{{2}} z ::: {files} cl ::: aude", f"parallel mv {{1}}{{2}} z ::: {globs}", f"parallel mv {{1}}{{2}} z ::: {files}", "parallel mv " + "".join("{%d}" % i for i in range(40)) + " z ::: a* b*")
        self.check_not_denied(f"parallel mv {{1}} {{2}}/{{1/}} ::: {files} ::: x y", f"parallel mv {{2}}_{{1/}} z ::: {files} ::: x y", f"parallel mv {{1}}{{2}} z ::: {files.replace('docs/', '')}", "parallel mv {1}{2} z ::: 'f1*' 'f2*'")

    def test_number_of_choices(self):
        """Past MAX_CHOICES the names that make no difference count once, unless a link may have one of them."""
        for values, places, expected in ((1, 40, 1), (0, 3, 1), (64, 2, moves.MAX_CHOICES), (4097, 1, 4097), (65, 2, 65 ** 2), (10 ** 5, 10 ** 5, 10 ** 5)):
            with self.subTest(values=values, places=places):
                self.assertEqual(moves.number_of_choices(values, places), expected)

        def taken(count, has_link):
            words = (moves.Move(("{1}{2}",), (), (), False, ()), PLACES)
            return {path for path, _ in moves.carried([words], lambda: [(f"x{i:02}", PLACES) for i in range(count)], set(), lambda word: [word], lambda folder, places: places, lambda folder, places: has_link).taken}
        for count, has_link, is_whole in ((64, False, True), (65, False, False), (65, True, True)):
            with self.subTest(count=count, has_link=has_link):
                self.assertEqual("x01x02" in taken(count, has_link), is_whole)

    def test_one_target_of_many_moves(self):
        """A target is filled in and judged once, not once for each move that has it: 2,000 moves of 2,000 files took 9 s."""
        listed = [(f"~/v{i}/a", PLACES) for i in range(50)]
        for target, expected in (("~/b/{}", 0), ("~/{}", 51)):
            words = [(moves.Move((), (f"a{i}",), (target,), False, ()), PLACES) for i in range(40)]
            with self.subTest(target=target), mock.patch.object(moves, "link_source", wraps=moves.link_source) as judged:
                found = moves.carried(words, lambda: listed, set(), lambda word: [word], lambda folder, places: places, lambda folder, places: False)
                self.assertEqual((len(found.replaced), judged.call_count), (expected, 1))

    def test_when_two_values_are_joined(self):
        """Every choice counts when a value may spell the name of a folder together with another one, or lies below a link."""
        files = [f"x{i:02}" for i in range(65)]
        for text, last, link, is_whole in (("{1}{2}", "q/a", "", True), ("{1}{2}", "qa", "", False), ("{1}{2/}", "q/a", "", False), ("{1}{2/.}", "q/a", "", False), ("{1/}{2}", "q/a", "", True), ("{1}{2.}", "q/a", "", True),
                                           ("{2/}_{1}{2/}", "q/a", "", True), ("{1}_{2/}", "a/l/b/c", "a", True), ("{1}_{2/}", "a/l/b/c", "a/l", True), ("{1}_{2/}", "a/l/b/c", "b", False), ("~/{1}_{2/}", "/a/l", "~//", True)):
            with self.subTest(text=text, last=last, link=link):
                words = (moves.Move((text,), (), (), False, ()), PLACES)
                found = moves.carried([words], lambda: [(value, PLACES) for value in (*files, last)], set(), lambda word: [word], lambda folder, places: places, lambda folder, places: folder == link).taken
                self.assertEqual(any("x01" in path and "x02" in path for path, _ in found), is_whole)

    def test_two_placeholders_in_a_folder(self):
        """Two values may spell the name of any folder, so a list that is too long for all their choices is too much."""
        files = " ".join(f"docs/f{i}.md" for i in range(2000))
        self.check_denied(f"parallel mv {{1}}{{2}}/x z ::: {files} ::: a b", f"parallel mv {{1}}/{{2}}/x z ::: {files} ::: a b")
        self.check_not_denied(f"parallel mv {{1}}/x z ::: {files}", "parallel mv {1}{2}/x z ::: a b ::: c d")

    def test_long_globs(self):
        for size, expected in ((moves.MAX_GLOB_CHARS, ("a" * moves.MAX_GLOB_CHARS,)), (moves.MAX_GLOB_CHARS + 1, ("*",))):
            self.assertEqual((moves.name_globs("a" * size), moves.fd_globs("a" * size)), (expected, expected))

    def test_filled_characters(self):
        def taken(count):
            words = (moves.Move(("~/{}",), (), (), False, ()), PLACES)
            return moves.carried([words], lambda: [(f"{i:04}", PLACES) for i in range(count)], set(), lambda word: [word], lambda folder, places: places, lambda path, places: False).taken
        self.assertIn("~/0009", {path for path, _ in taken(10)})
        self.assertNotIn(moves.UNSETTLED, {path for path, _ in taken(10)})
        with mock.patch.object(moves, "MAX_FILLED_CHARS", 1000):
            self.assertEqual({path for path, _ in taken(1000)}, {moves.UNSETTLED})
        self.assertTrue(paths.held_ways(moves.UNSETTLED, PLACES))


class ReadingTests(unittest.TestCase):
    def test_the_words_of_a_move(self):
        M = moves.Move
        for command, expected in (
                ("mv a b z", [M(("a", "b"), ("a", "b"), ("z",), False, ())]), ("mv -t z a", [M(("a",), ("a",), ("z",), False, ())]), ("mv a", [M(("a",), ("a",), (), False, ())]), ("mv", [M((), (), (), False, ())]),
                ("mv --exchange a z", [M(("a", "z"), ("a",), ("z",), True, ())]), ("cp -r a z", [M((), ("a",), ("z",), False, ())]), ("rsync -a a/ z", [M((), (), ("z",), False, ())]),
                ("rsync --del a/ z", [M(("z/",), (), ("z",), False, ())]), ("rsync --remove-source-files a z", [M(("a",), ("a",), ("z",), False, ())]), ("rsync --del a/ h:z", [M((), (), (), False, ())]),
                ("rsync --del a/ localhost:z", [M(("~/z/",), (), ("~/z",), False, ())]), ("rename s/a/b/ x", [M(("x",), (), (), False, ())]), ("rename a b x", [M(("a", "b", "x"), (), (), False, ())]),
                ("gio trash a", [M(("a",), (), (), False, ())]), ("gio open a", []), ("env -C d mv a z", [M(("a",), ("a",), ("z",), False, ("d",))]), ("xargs mv -t z", [M((), (), ("z",), False, ()), M(("{}", "{}"), ("{}", "{}"), ("z",), False, ())]), ("xargs -I% mv -t z", [M((), (), ("z",), False, ()), M(("{}", "{}"), ("{}", "{}"), ("z",), False, ())]),
                ("xargs -I% -n1 mv % z", [M(("%",), ("%",), ("z",), False, ())]), ("xargs -n2 -I% mv % z", [M(("%",), ("%",), ("z",), False, ())]), ("xargs -I% -n2 mv % z", [M(("%",), ("%",), ("z",), False, ()), M(("%", "z", "{}"), ("%", "z", "{}"), ("{}",), False, ())]),
                ("xargs -I% -L1 mv % z", [M(("%",), ("%",), ("z",), False, ()), M(("%", "z", "{}"), ("%", "z", "{}"), ("{}",), False, ())]), ("env -C d sudo -uDAVE mv a z", [M(("a",), ("a",), ("z",), False, ("d", "AVE"))]), ("find d -execdir mv a z", [M(("a",), ("a",), ("z",), False, ("{//}",))]),
                ("mv -S .old a z", [M(("a",), ("a",), ("z",), True, ())]),
                ("xargs -I% mv % z", [M(("%",), ("%",), ("z",), False, ())]), ("fd a -xmv -t z", [M(("{}",), ("{}",), ("z",), False, ())]), ("parallel mv {} z ::: a", [M(("{}",), ("{}",), ("z",), False, ())]), ("ls a", []), ("", [])):
            with self.subTest(command=command):
                self.assertEqual(list(dict.fromkeys(moves.read_moves(command.split()))), expected)

    def test_the_tests_of_a_search(self):
        for args, starts, tests, depth in (
                ("~ -name a", ("~",), (("a",),), None), ("~ -iname A -name b", ("~",), (("a", "A"), ("b",)), None), ("~ -name \\.a\\*", ("~",), ((".a[*]",),), None), ("~ -name [\\.]a", ("~",), (("*",),), None), ("~ -name .[!C]*", ("~",), ((".[!c]*", ".[!C]*"),), None), ("~ -name a -exec mv {} z ;", ("~",), (("a",),), None), ("~ -exec mv {} z ; -name a", ("~",), (), None),
                ("~ -name a , -print", ("~",), (), None), ("~ ( -name a -o -name b )", ("~",), (), None), ("~ ! -name a", ("~",), (), None), ("-L a b -maxdepth 1", ("a", "b"), (), 1), ("-maxdepth 1 -maxdepth 3", (".",), (), 3),
                ("-maxdepth $N", (".",), (), None), ("", (".",), (), None)):
            with self.subTest(find=args):
                search = moves.read_find(args.split())
                self.assertEqual((search.starts, search.tests, search.depth, search.first, search.sees_hidden), (starts, tests, float("inf") if depth is None else depth, 0, True))
        for args, starts, tests, hidden in (
                ("a", ("./.",), (("*a*",),), False), ("^a\\.b$ ~", ("~",), (("a.b",),), False), ("a.b ~", ("~",), (("*a?b*",),), False), ("a|b ~", ("~",), (("*",),), False), ("-Hg *.md ~ /x", ("~", "/x"), (("*.md",),), True), ("-g *.{md,txt}", ("./.",), (("*.md", "*.txt"),), False), ("-g {a}", ("./.",), (("*",),), False), ("-g {1..3}", ("./.",), (("*",),), False), ("-g \\{a", ("./.",), (("*",),), False), ("-g \\.a", ("./.",), ((".a",),), False),
                ("-e md -e txt . d", ("./d",), (("*?*",), ("*.md", "*.txt")), False), ("-p x ~", ("~",), (), False), ("-u -x mv", ("./.",), (("*?*",),), True), ("--base-directory d a s", ("d/s",), (("*a*",),), False)):
            with self.subTest(fd=args):
                search = moves.read_fd(args.split())
                self.assertEqual((search.starts, search.tests, search.sees_hidden, search.first), (starts, tests, hidden, 1))

    def test_what_a_program_prints(self):
        def listed(command):
            return moves.listed(command.split(), PLACES, lambda word: [word])
        for command, expected in (("ls -A ~", [".claude"]), ("ls ~", []), ("ls ~/.claude", ["claude-crew"]), ("ls -d ~/.claude", ["~/.claude"]), ("ls ~/src", []), ("echo a b", ["a", "b"]), ("cat a", []), ("pwd", ["."]),
                                  ("find ~ -name .claude", ["~/.claude", "~/ordinary-name", "~/.claude/ordinary-name"]), ("find ~ -maxdepth 1 -name a", ["~/ordinary-name"]), ("find ~/.claude/claude-crew -name a", ["~/.claude/claude-crew"]), ("find ~ -name a -printf %h/%f", []),
                                  ("find ~/.claude -name a -printf %h", ["~/.claude/ordinary-name", ".claude/ordinary-name", "ordinary-name", "~/.claude/ordinary-name/.."]), ("find ~/src -name a", []), ("find ~ -name .claude -printf %f", ["~/.claude", ".claude", "~/.claude/.."]), ("fd . ~", ["~/ordinary-name"]), ("fd -H .claude ~", ["~/.claude", "~/ordinary-name", "~/.claude/ordinary-name"]), ("basename a/b", ["b"]), ("dirname a/b", ["a/b/.."]), ("xargs dirname", ["{//}"]), ("xargs basename", ["{/}"]), ("dirname {}", ["{}/..", "{//}"])):
            with self.subTest(command=command):
                self.assertEqual(listed(command), expected)

    def test_the_parts_of_a_placeholder(self):
        for form, expected in (("{}", "d/a.b"), ("{/}", "a.b"), ("{//}", "d/a.b/.."), ("{.}", "d/a"), ("{/.}", "a"), ("{1}", "d/a.b"), ("x/{}/y", "x/d/a.b/y"), ("{x}", None)):
            with self.subTest(form=form):
                found = moves.carried([(moves.Move((form,), (), (), False, ()), PLACES)], lambda: [("d/a.b", PLACES)], set(), lambda word: [word], lambda folder, places: places, lambda path, places: False)
                self.assertEqual({path for path, _ in found.taken} - {form, "{}", "x/{}/y"}, {expected} - {None})

    def test_what_follows_from_a_listed_value(self):
        for value, expected in (("d/a", ["a", "d/a/.."]), ("d/a/..", ["d", "d/a/../.."]), ("$f", []), ("$f/..", []), ("{}", []), (moves.SUBST, []), (moves.SUBST + "/..", []), ("$X/.claude/x", ["x", "$X/.claude/x/.."]), ("$X/a", ["a"]), ("$1/..", []), ("${10}", []), ("$@", []), ("$1/.claude/x", ["x", "$1/.claude/x/.."]), ("a/..", [".", "a/.."]), ("~/ordinary-name", ["ordinary-name", "~/ordinary-name/.."]), (moves.PlainFile("~/a"), ["~/a/.."])):
            with self.subTest(value=value):
                asked = [("{//}", PLACES), ("{/}", PLACES)]
                self.assertEqual([found for found, _ in moves.with_parts([*asked, (value, PLACES)])][3:], expected)
        fed = [("{//}", PLACES), (moves.ANY_FOLDER, PLACES), (moves.PlainFile("~/a"), PLACES)]  # xargs dirname
        self.assertEqual([found for found, _ in moves.with_parts(fed)][3:], ["~/a/.."])

    def test_which_words_a_folder_fills(self):
        """What `$(dirname "$1")` gives is no value of `$1`: a PrintedFolder. What a pipe hands on is a value like any other."""
        for marks, value, expected in (
                (["{//}"], "d/a", [("d/a/..", True)]), (["{//}", moves.PIPED_FOLDER], "d/a", [("d/a/..", False)]), (["{//}", moves.PIPED_FOLDER], moves.PlainFile("~/a"), [("~/a/..", True)]),
                (["{//}", moves.ANY_FOLDER], moves.PlainFile("~/a"), [("~/a/..", False)]), ([moves.FED_FOLDER], "d/a", [("d/a/..", True)]), (["{//}", "{//}"], "~/a/b", [("~/a/b/..", True), ("~/a/b/../..", True)]), ([], "d/a", [])):
            with self.subTest(marks=marks, value=value):
                found = moves.with_parts([*((mark, PLACES) for mark in marks), (value, PLACES)])
                self.assertEqual([(str(text), isinstance(text, moves.PrintedFolder)) for text, _ in found if text not in (*marks, value)], expected)

    def test_the_folder_of_a_path(self):
        for path, expected in (("a", "a/.."), ("a/b", "a/b/.."), ("a/..", "a/.."), ("a/b/../..", "a/b/../.."), (".", "./.."), ("..", "../.."), ("~", "~/.."), ("~/a/..", "~/a/../.."), ("$X/..", "$X/../.."), (moves.SUBST + "/..", moves.SUBST + "/../.."), ("/", "//..")):
            with self.subTest(path=path):
                self.assertEqual(moves.folder_of(path), expected)

    def test_what_a_dirname_prints(self):
        """The name stays in it, because `xargs -I%` may still fill it. That of an unknown path may be the working folder."""
        for word, expected in (("$f", ["$f/.."]), ("$0", ["$0/.."]), (moves.SUBST, [moves.SUBST + "/..", "{//}"]), ("$f/.claude/x", ["$f/.claude/x/.."]), ("a", ["a/.."]), ("%", ["%/.."]), ("{}", ["{}/..", "{//}"])):
            self.assertEqual(moves.listed(["dirname", word], PLACES, lambda word: [word]), expected, word)

    def test_the_code_of_parallel(self):
        for text, expected in (("a {= s/x// =} b", ["a", moves.UNSETTLED, "b"]), ("{=x=} {=y=}", [moves.UNSETTLED] * 2), ("a {= b", ["a", "{=", "b"]), ("=} a", ["=}", "a"]), ("x/{=1 y; =}/z", [moves.UNSETTLED]), ("", []),
                               ("{=} a", ["{=}", "a"]), ("{=} {= x =}", ["{=}", moves.UNSETTLED]), ("{=}=} a", [moves.UNSETTLED, "a"]), ("{= {= =}", ["{=", moves.UNSETTLED])):
            with self.subTest(text=text):
                self.assertEqual(moves.without_code(text.split()), expected)

    def test_the_options_of_a_parallel(self):
        """Only options that leave the placeholders as they are count as plain, and none may come from somewhere else."""
        for options, expected in (("", True), ("-j4", True), ("-kj 4", True), ("--jobs 4 --bar", True), ("--job=4", False), ("--jobs=4", True), ("--d ,", False), ("--tag --bar", True), ("-j 4 --tagstring --plu", False), ("--Jobs 4", False), ("--halt now,fail=1", True), ("-0 -a list", True), ("-j $N", True), ("-j$N", True), (f"-kj{moves.SUBST}", True), ("--joblog $L --retries $N", True), ("-j *", False), ("-j $@", False), ("-j -1", True), ("-j -1.x", False), ("-I $X", False), ("-I% -j$N", True), ("-j$N $O", False), ("-j$N --plus", False), ("-L1 -s 9", True), ("-", False), ("-j 4 --tagstring {1}", True), ("--jobs=${N[@]}", False), ("-i", False), ("--replace", False), ("--replace=X", False), ("-I% -N2", True), ("--dry-run --eta", True),
                                  ("--", True), ("--plus", False), ("--plu", False), ("--par ,,,,", False), ("--rpl=x", False), ("--rp x", False), ("-J p", False), ("-kJ p", False), ("--profile p", False), ("--dnr x", False), ("--er x", False), ("-U x", False),
                                  ("--header :", False), ("--colsep ,", False), ("-C,", False), ("-d ,", False), ("-d \\n", False), ("--wd d", False), ("--trim lr", False), ("--new", False), ("-j4 --plus", False), ("$O", False), ("-$O", False), ("--pl*", False), ("[-]-plus", False)):
            with self.subTest(options=options):
                self.assertEqual(moves.is_plain_parallel(["parallel", *options.split(), "mv", "{}", "z"]), expected)
        for text, expected in (("a b", True), ("env PARALLEL=x parallel mv", False), ("PARALLEL_HOME=x parallel mv", False), ("MY_PARALLEL=x parallel mv", True), ("parallel parallel --plus mv", False), ("parallel mv {} --plus ::: a", True)):
            self.assertEqual(moves.is_plain_parallel(text.split()), expected, text)
        for count, expected in ((moves.MAX_PARALLELS, True), (moves.MAX_PARALLELS + 1, False)):
            self.assertEqual(moves.is_plain_parallel(["parallel"] * count + ["mv"]), expected, count)

    def test_the_free_form_of_a_separator(self):
        """One plain separator, for the only parallel of the command, with nothing in front of it and no -I."""
        for words, expected in (("parallel --colsep , mv a", "parallel mv a"), ("parallel -j4 --colsep=: --bar mv a", "parallel -j4 --bar mv a"), ("parallel -C, mv a", "parallel mv a"), ("parallel -kC \\t mv a", "parallel mv a"), ("parallel -d \\n mv a", "parallel mv a"),
                                ("parallel --delimiter=\\n mv a", "parallel mv a"), ("parallel --colsep == mv a", None), ("parallel --colsep== mv a", "parallel mv a"), ("parallel -C , -C : mv", "parallel -C : mv")):
            with self.subTest(words=words):
                self.assertEqual(moves.without_separator(words.split()), (expected or words).split())
        for words in ("-d ,", "-d \\t", "--colsep ,,", "--colsep .", "--colsep /", "--colsep a", "--colsep [,]", "--colsep \\|", "--colsep $S", "--colsep=", "--colsep= ,", "--colsep é", "-C , -I%", "-I% -C ,", "-kI% -C ,", "-C , -kI %", "--joblog -C ,", "-C", "$O -C ,"):
            with self.subTest(words=words):
                given = ["parallel", *words.split(), "mv", "a"]
                self.assertIs(moves.without_separator(given), given)
        for words in ("env parallel -C , mv a", "parallel -C , parallel mv a", "parallel parallel -C , mv a", "xargs -d , mv a", "parallel cp -d a", "parallel mv a"):
            with self.subTest(words=words):
                given = words.split()
                self.assertIs(moves.without_separator(given), given)
        for segments, expected in (((), False), (("parallel -C , mv a",), False), (("parallel -C , mv a", "ls"), False), (("parallel -C , mv a", "parallel gzip"), True), (("parallel -C , echo", "parallel mv a"), False), (("parallel mv a", "parallel mv b"), False)):
            with self.subTest(segments=segments):
                self.assertEqual(moves.mixes_separators({tuple(text.split()) for text in segments}), expected)

    def test_a_separator_of_a_parallel(self):
        """Each value also counts as its parts, the empty ones too, and one without the separator keeps its kind."""
        for words, expected in (("parallel --colsep , mv", [","]), ("parallel -kC: mv", [":"]), ("parallel -j4 -C ; --colsep=, mv", [";", ","]), ("parallel --colsep . mv", []), ("parallel mv", []), ("xargs -C , mv", [])):
            with self.subTest(words=words):
                self.assertEqual([word for word in moves.handed_words(words.split(), "", True) if isinstance(word, moves.Separator)], expected)
        file = moves.PlainFile("~/x/ordinary-name")
        for value, expected in (("a,b", ["a,b", "a", "b"]), (",b,", [",b,", "", "b", ""]), ("ab", ["ab"]), (",", [",", "", ""]), ("é,b:c", ["é,b:c", "é", "b:c"])):
            with self.subTest(value=value):
                self.assertEqual(moves.with_parts([(moves.Separator(","), PLACES), (value, PLACES)]), [(part, PLACES) for part in expected])
        self.assertIsInstance(moves.with_parts([(moves.Separator(","), PLACES), (file, PLACES)])[0][0], moves.PlainFile)

    def test_the_command_of_a_parallel(self):
        """Where it starts, behind options with a value in the same word, after `=`, and in the next word."""
        for words, expected in (("mv a", 0), ("-j4 mv a", 1), ("-j 4 mv a", 2), ("--jobs 4 --bar mv a", 3), ("--jobs=4 mv a", 1), ("-kj $N mv a", 2), ("-- mv a", 1), ("-- -x", 1), ("", 0), ("-j", 2), ("-j4 $O mv", None), ("--plus mv a", None), ("--job 4 mv a", None)):
            with self.subTest(words=words):
                self.assertEqual(moves.plain_command(words.split(), 0), expected)

    def test_the_words_that_a_parallel_hides(self):
        whole = moves.Move((moves.UNSETTLED,), (moves.UNSETTLED,), ("~/.claude",), False, ())
        for command, expected in (("parallel --plus mv a z", whole), ("parallel --plus cp a z", whole._replace(taken=())), ("parallel --plus trash a", moves.Move(tuple(moves.UNREAD_WORDS), (), (), False, ())), ("parallel mv -t{=x=} a", whole),
                                  ("mv a parallel --plus", moves.Move(("a",), ("a",), ("parallel",), False, ())),
                                  ("parallel --plus xargs mv a", whole), ("parallel --plus find . -exec echo ; -exec mv a z ;", whole), ("parallel find . -exec echo ; -exec mv -t{=x=} a ;", whole), ("parallel xargs mv -t{=x=} a", whole)):
            with self.subTest(command=command):
                self.assertEqual(moves.read_moves(command.split()), [expected])

    def test_a_later_command_of_a_find(self):
        """What stands in front of the find counts for each of its commands, up to MAX_FOLDERS folders."""
        def found(count, command="find . -exec true ; -exec mv a z ;"):
            return moves.read_moves(["env", *(f"-Cd{i}" for i in range(count)), *command.split()])
        for command, expected in (("find . -exec true ; -exec mv a z ;", ("d0",)), ("find . -execdir true ; -exec mv a z ;", ("d0",)), ("find . -exec true ; -execdir mv a z ;", ("d0", moves.FOLDER_HOLE)), ("fd a . -x true ; -x mv a z ;", ("d0",))):
            self.assertEqual([move.folders for move in found(1, command)], [expected], command)
        for command in ("env -u find -C x find . -exec true ; -exec mv a z ;", "sudo -u find -D x find . -exec true ; -exec mv a z ;", "env -u fd -C x fd . -x true ; -x mv a z ;", "env -u -exec -C x find . -exec true ; -exec mv a z ;", "env -u ; -C x find . -exec true ; -exec mv a z ;", "env -u + -C x fd . -x mv a z ;"):
            self.assertEqual(moves.read_moves(command.split())[0].folders, ("x",), command)
        self.assertEqual(moves.read_moves("find env -C x -exec true ; -exec mv a z ;".split())[0].folders, ())
        for count, taken in ((moves.MAX_FOLDERS, ("a",)), (moves.MAX_FOLDERS + 1, (moves.UNSETTLED,))):
            self.assertEqual([move.taken for move in found(count)], [taken], count)
        self.assertEqual(moves.read_moves("parallel find {} -exec true ; -exec mv {= x =} z ; ::: a".split())[0].taken, (moves.UNSETTLED,))

    def test_a_program_that_prints_no_operand(self):
        """Only options that are known not to print, and only words in front of the program that are no option of a wrapper."""
        for command, expected in (("mv a b", True), ("mv -fn a b", True), ("cp -rp -- a b", True), ("ln -s a b", True), ("mkdir -p a", True), ("cp --backup=numbered a b", True), ("mv --target-directory=/x a", True), ("mv -t /x a", True), ("mv a b)", True), ("", False), ("sudo", False), ("ls a", False),
                                  ("mv -v a b", False), ("cp -rv a b", False), ("ln -sv a b", False), ("mkdir -pv a", False), ("mv --verbose a b", False), ("mv --verb a b", False), ("cp --debug a b", False), ("mv -i a b", False), ("mv a b -v", False), ("mv \\-v a b", False), ("mv '-'v a b", False), ("mv ''-v a b", False), ("rsync -a a b", False),
                                  ("mv $O a", False), ("mv \"$O\" a", False), ("mv \x01O a", False), ("mv ${O} a", False), ("mv -$O a", False), ("mv * b", False), ("mv {-v,a} b", False), ("mv {} b", True), ("mv {1/} b", True), ("mv $(basename $O) a", False), ("mv -$(dirname v) a", False),
                                  ('mv "$1" "$(dirname "$1")/x"', True), ("mv $f `dirname $f`/x", True), ("mv \x01f \x01(dirname \x01f)/x", True), ('cp "$f" "$(dirname "$f")/$(basename "$f" .txt).bak"', True), ('mv "$f" "$g" "$(dirname "$f")/x"', False), ("mv ) ls a", False), ("a|mv ) ls", False),
                                  ("LC_ALL=C sudo mv a b", True), ("if ! mv a b", True), ("do { /bin/mv a b", True), ("sudo env A=b nice mv a b", True), ("env -u mv ls a", False), ("exec -a mv ls a", False), ("sudo -u cp ls a", False), ("sudo -n mv a b", False), ('A="x mv" ls a', False), ("'A=x' mv a b", False), ("A=$B mv a b", False), ("command -v mv a", False)):
            with self.subTest(command=command):
                self.assertEqual(moves.keeps_words(command), expected)

    def test_a_started_dirname(self):
        marks = {"{//}", "{/}", moves.ANY_FOLDER}
        for words, expected in ((["xargs", "dirname"], {"{//}", moves.ANY_FOLDER}), (["find", "~", "-exec", "dirname", "{}"], {"{//}", moves.ANY_FOLDER}), (["fd", "a", "-x", "basename"], {"{/}"}), (["xargs", "sh", "-c", 'dirname "$1"'], {"{//}", moves.ANY_FOLDER}),
                                (["dirname", "a"], set()), (["xargs", "sh", "-c", "mv % $(dirname %)/x"], set()), (["xargs", "sh", "-c", "mv % \x01(dirname %)/x"], set()), (["xargs", "sh", "-c", "mv % `dirname %`"], set()), (["xargs", "mydirnames"], set()),
                                (["xargs", "sh", "-c", 'echo $(dirname "$1")'], {"{//}", moves.ANY_FOLDER}), (["xargs", "sh", "-c", "cat <<< `dirname $1`"], {"{//}", moves.ANY_FOLDER}), (["parallel", "echo", "$(dirname {})"], {"{//}", moves.ANY_FOLDER}),
                                *((["xargs", "sh", "-c", script], {"{//}", moves.ANY_FOLDER}) for script in ('ls -d "$(dirname "$1")"', 'd=$(dirname "$1"); echo $d', 'mv a b; ls -d `dirname $1`', 'cd "$(dirname "$1")"; pwd', "echo mv $(dirname a)", "x mv $(dirname a)",
                                                                                                           "mv a $(echo $(dirname $1) >&2)", "mv a `echo $(dirname $1) >&2`", "mv a b <<< $(dirname $1)", "rsync -nav $(dirname $1) x", "gio list $(dirname $1)", "[ -w $(dirname %) ] && mv a b")),
                                *((["xargs", "sh", "-c", script], set()) for script in ("mv % $(dirname %)/x; echo done", "echo %; sudo /bin/mv % `dirname %`/x", "if [ -f % ]; then LC_ALL=C cp % $(dirname %)/x; fi", "mkdir -p x/$(dirname %) && mv % x/%", "for f; do { mv $f $(dirname $f)/x; }; done")),
                                (["parallel", "-j4", "mv {}", "$(dirname {})/x"], set()), (["parallel", "-j4", "mv {}", "$(dirname {})/x;", "ls", "$(dirname {})"], {"{//}", moves.ANY_FOLDER}),
                                (["env", "parallel", "-j4", "--bar", "mv {}", "$(dirname {})/x", ":::", "*", "-v"], set()), (["parallel", "--tagstring", "mv", "ls", "$(dirname {})"], {"{//}", moves.ANY_FOLDER}), (["parallel", "--plus", "mv", "{}", "$(dirname {})/x"], {"{//}", moves.ANY_FOLDER}),
                                (["find", ".", "-exec", "sh", "-c", 'mv "$1" "$(dirname "$1")/x"', ";", "-print"], set()), (["sh", "-c", "echo $(dirname a)"], set())):
            with self.subTest(words=words):
                self.assertEqual(marks.intersection(moves.handed_words(words, "", True)), expected)

    def test_a_script_that_passes_a_folder_on(self):
        for script, expected in (('d=$(dirname "$1"); mv "$1" "$d/x"', False), ('ls "$(dirname "$1")" 2>/dev/null || true', False), ("mv -v % `dirname %`", False), ("echo $(dirname %) >&2", False), ("mv a b | cat", False),
                                 ("ls $(dirname %) | cat", True), ("ls $(dirname %) |& cat", True), ("ls $(dirname %) >l", True), ("cat <<< $(dirname %)", True), ("mv $(ls $(dirname %)) z", True), ("mv `ls $(dirname %)` z", True),
                                 ("eval mv $(dirname %) z", True), ("bash -c \"mv $(dirname %) z\"", True), ("(cd $(dirname %))", True), ("dirname", True)):
            with self.subTest(script=script):
                self.assertEqual(moves.passes_folder(["xargs", "sh", "-c", script]), expected)
        self.assertTrue(moves.passes_folder(["parallel", "ls", "$(dirname {})"]))
        for handed, expected in (([], []), (["a", "{//}"], ["a", "{//}"]), (["a", "{//}", moves.ANY_FOLDER, moves.FED_FOLDER], ["a", moves.FED_FOLDER])):
            self.assertEqual(moves.without_folder(handed), expected)

    def test_a_here_string(self):
        for command, to_terminal, to_file in (("xargs mv", True, True), ("cat", True, False), ("sort", True, False), ("done", True, True), ("mv", False, False), ("env cat", True, False)):
            for is_printed, expected in ((True, to_terminal), (False, to_file)):
                with self.subTest(command=command, is_printed=is_printed):
                    self.assertEqual(moves.handed_words(command.split(), "x", is_printed), ["x"] * expected)

    def test_a_piece_of_a_name(self):
        for value, expected in (("cl", "cl"), ("AUDE.x", "AUDE.x"), ("a/cl", "a/cl"), ("img1.png", "ordinary-name"), ("x1/../cl", "ordinary-name/../cl"), ("*x", "*x"), ("$x", "$x"), ("", ""), ("~/x1", "~/ordinary-name")):
            self.assertEqual(moves.as_piece(value, ".claude\nclaude-crew"), expected, value)

    def test_an_ordinary_name_is_judged_like_every_other_one(self):
        for name in ("a", "a.txt", "é", "x-1", "A_b"):
            self.assertTrue(paths.is_ordinary(name, PLACES), name)
        for name in ("", ".", "..", ".claude", "CLAUDE-CREW", "claude", "u", "home", "mode.json", "crewoff-x.json", "*", "a?", "$X", "{}", "/safe-var.PWD."[1:]):
            self.assertFalse(paths.is_ordinary(name, PLACES), name)
        for text, expected in (("$X", True), ("$f1", True), ("$HOME", False), ("$PWD", False), ("$CLAUDE_CONFIG_DIR", False), ("$X/a", False), ("a", False), ("${X}", False)):
            self.assertEqual(paths.is_unknown_variable(text, PLACES), expected, text)

    def test_a_cheap_test_before_a_glob(self):
        for name, glob, expected in ((".claude", "*cl*", True), (".claude", ".cl?ude", True), (".claude", ".clx*", False), (".claude", ".[c]laude", True), (".claude", "*", True), (".claude", "*.md", False), ("a", "", False)):
            self.assertEqual(paths.glob_matches(name, glob), expected, glob)


class MadeUpNameTests(unittest.TestCase):
    """may_match(): a glob against a runtime name that has a `*` of its own."""

    def test_it_agrees_with_trying_every_name(self):
        """Every glob of up to 4 parts against every name with up to 3 made-up characters, for a small alphabet."""
        with mock.patch.object(moves, "MADE_UP", "01-"):
            names = [f"g-{''.join(middle)}.c" for size in range(4) for middle in itertools.product("01-", repeat=size)]
            wrong = []
            for size in range(5):
                for parts in itertools.product(("g", "-", "0", ".c", "*", "?", "[01]", "[!0]", "x"), repeat=size):
                    glob = "".join(parts)
                    if any(fnmatch.fnmatchcase(name, glob) for name in names) and not moves.may_match("g-*.c", glob):
                        wrong.append(glob)
                    elif "g-" not in glob and "x" in glob and moves.may_match("g-*.c", glob):
                        wrong.append(glob)
            self.assertEqual(wrong, [])

    def test_what_may_and_may_not_match(self):
        cache, state = "guard-*.cache", "crewoff*.json"
        for name, glob, expected in (
                (cache, "guard-00*", True), (cache, "guard-0011223344556677.cache", True), (cache, "guard--00.cache", True), (cache, "guard-cpython-*", True), (cache, "*.cache", True), (cache, "*", True),
                (cache, "*3f*", True), (cache, "*.[c]ache", True), (cache, "????????????*", True), (cache, "[!a]*", True), (cache, "*x*", False), (cache, "guard-*.md", False), (cache, "guard-.cach", False),
                (cache, "*backup*", False), (cache, "", False), (cache, "guard_*.cache", False), (cache, "[!g]*", False), (cache, "?", False), (cache, "x" * 300, True),
                (state, "crewoff-s1.json", True), (state, "crewoff.json", True), (state, "crew*", True), (state, "*2f33.json", True), (state, "*.jsonl", False), (state, "*notes*", False),
                ("mode.json", "mode.*", True), ("mode.json", "guard-*", False)):
            with self.subTest(name=name, glob=glob[:40]):
                self.assertEqual(moves.may_match(name, glob), expected)

    def test_a_long_glob_is_quick(self):
        for glob in ("*" * 256, "[" * 256, "*0" * 128, "?" * 256, "*[0-9]" * 42, "g*" * 100_000, "[" * 200_000):
            start = time.perf_counter()
            moves.may_match("guard-*.cache", glob)
            self.assertLess(time.perf_counter() - start, 0.5, glob[:12])


class CostTests(MoveTestCase):
    def test_a_long_list_next_to_a_mover_takes_linear_work(self):
        """Counted in characters of all different paths that are worked out, not in seconds: four times the list, about four times the work."""
        shapes = {"parallel mv {1} {2} ::: LIST": ",", "parallel --colsep , mv {1} {2} ::: LIST": ",", "parallel mv {1} {2} ::: *.x,LIST": ",", "parallel mv {1} {2} ::: LIST ": " ", "mv x LIST": ",",
                  "echo LIST | xargs -I% mv % out/": " ", "mv LIST out/": " ", "ln -s a l; mv x LIST; rm -rf l/x": ","}
        scope = guard.rooted.__wrapped__.__globals__

        def characters(command):
            counted, work = set(), scope["anchored"]

            def counting(text, *rest):
                counted.add(text)
                return work(text, *rest)
            guard.absolute.cache_clear()
            guard.rooted.cache_clear()
            with mock.patch.dict(scope, anchored=counting):
                self.decisions(command, HOME, WORK)
            return sum(map(len, counted))
        for shape, sign in shapes.items():
            for name in ("fN", "dN/fN"):
                short, long = (characters(shape.replace("LIST", sign.join(name.replace("N", str(10_000 + i)) for i in range(count)))) for count in (1000, 4000))
                with self.subTest(shape=shape, name=name):
                    self.assertGreater(short, 0)
                    self.assertLess(long, 6 * short)

    def test_long_commands(self):
        size = base.LONG
        texts = {"fd": "fd x -x mv {} z;" * (size // 16), "fd paths": "fd . " + "xx " * (size // 3) + "-x mv {} z", "trash": "trash " + "aa " * (size // 3), "parallel": "parallel mv {} z ::: " + "aa " * (size // 3),
                 "globs": "mv " + "".join(f"x{i}/* " for i in range(size // 9)) + "z", "xargs": "echo a;" * (size // 7) + "echo a | xargs mv -t z", "landings": "ln -s ~ h; cp " + "x/claude-crew " * (size // 14) + "z",
                 "variables": "".join(f'mv "$f{i}" z;' for i in range(size // 14)), "renames": "ln -s ~ h0;" + "".join(f"mv h{i} h{i + 1};" for i in range(size // 14)) + "cp -r x/claude-crew h9/"}
        for name, text in texts.items():
            with self.subTest(name=name):
                started = time.process_time()
                guard.classify_bash(text)
                self.assertLess(time.process_time() - started, base.MAX_SECONDS)


if __name__ == "__main__":
    unittest.main()
