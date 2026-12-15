"""Checks for telling a check from a mention of one. Run with the others: python3 tests/test_agents.py"""
import agents
from test_agents import within


CHECK_COMMAND_CASES = (
    (False, "echo x | tee make.log", ["tee", "make.log"]),
    (False, "ssh build.example", ["ssh", "build.example"]),
    (False, "gzip build/x", ["gzip", "build/x"]),
    (False, "sha256sum build/out.tgz", ["sha256sum", "build/out.tgz"]),
    (False, "npm ls jest", ["npm", "ls", "jest"]),
    (False, "docker ps --filter name=make", ["docker", "ps", "--filter", "name=make"]),
    (True, "pytest | tee make.log", None),
    (True, "ssh fixture.example make test", ["ssh", "fixture.example", "make", "test"]),
    (True, "npm test", ["npm", "test"]),
    (True, "docker run fixture pytest", ["docker", "run", "fixture", "pytest"]),
    (True, "docker build .", ["docker", "build", "."]),
    (False, ". tests/env.sh", [".", "tests/env.sh"]),
    (False, ". tests/env.sh && echo hi", None),
    (False, "source build/env.sh", ["source", "build/env.sh"]),
    (False, "source build/venv/bin/activate && python app.py", ["source", "build/venv/bin/activate"]),
    (False, "source .env.test", ["source", ".env.test"]),
    (False, "source make.env", ["source", "make.env"]),
    (False, "source setup.sh pytest", ["source", "setup.sh", "pytest"]),
    (True, "source ./scripts/test.sh", ["source", "./scripts/test.sh"]),
    (True, ". ./build.sh", [".", "./build.sh"]),
    (True, "source -- lint", ["source", "--", "lint"]),
    (True, "source $dir/test.sh", ["source", "$dir/test.sh"]),
    (True, "source ./-setup.test.sh", ["source", "./-setup.test.sh"]),
    (True, "source -- -setup.test.sh", ["source", "--", "-setup.test.sh"]),
    (True, "source build/env.sh && pytest", None),
    (False, "source -setup.test.sh", ["source", "-setup.test.sh"]),
    (False, ". -x pytest", [".", "-x", "pytest"]),
    (False, "source --", ["source", "--"]),
    (False, ". build/ pytest", [".", "build/", "pytest"]),
    (False, "source -- .test.sh", ["source", "--", ".test.sh"]),
    (False, "source $test", ["source", "$test"]),
    (False, "source test*.sh", ["source", "test*.sh"]),
    (False, "source -- setup.sh pytest", ["source", "--", "setup.sh", "pytest"]),
    (True, ". -- test.bash", [".", "--", "test.bash"]),
    (True, "source build.dash", ["source", "build.dash"]),
    (True, ". lint.ksh", [".", "lint.ksh"]),
    (True, "source pytest.zsh", ["source", "pytest.zsh"]),
    (False, "source protest.sh", ["source", "protest.sh"]),
    (False, "source -- make.env", ["source", "--", "make.env"]),
    (False, "echo $'it\\'s' && cat > n <<'EOF'\nmake\nEOF", None),
    (False, "echo it's\ncat > n <<'EOF'\nmake\nEOF", None),
    (True, '(( x = 1 << BITS ))\nnpm test\nBITS', None),
    (False, 'cat sh<<EOF\nmake\nEOF', None),
    (False, "echo $'\\'' && cat <<EOF\nmake\nEOF", None),
    (False, "make\necho it's", None),
    (False, 'npm test && echo "it', None),
    (False, 'cat sh <<EOF\nmake\nEOF', None),
    (False, 'time /bin/cat sh<<EOF\nmake\nEOF', None),
    (False, '"cat" sh<<EOF\nmake\nEOF', None),
    (False, '\\cat sh<<EOF\nmake\nEOF', None),
    (False, 'echo bash<<EOF\nmake\nEOF', None),
    (False, 'sudo -u deploy cat sh<<EOF\nmake\nEOF', None),
    (False, '((x=1<<N))\ncat <<N\nmake\nN', None),
    (False, 'cat <<EOF\n(( x = 1 << BITS ))\nmake\nEOF', None),
    (True, "$'make'", None),
    (True, "bash -c $'npm test'", None),
    (False, "bash -c $'echo \\'foo; make\\''", None),
    (True, "echo $'it\\'s' && npm test", None),
    (True, "echo $$'a\\'; make; echo 'x'", None),
    (True, 'npm test && echo "it\'s"', None),
    (True, "echo \\' && make", None),
    (True, "ls # it's\nmake", None),
    (True, "make;# it's", None),
    (True, 'echo foo\\;# && npm test', None),
    (True, 'echo "$(grep "it\'s" f)" && npm test', None),
    (True, 'echo "`grep "it\'s" f`" && npm test', None),
    (True, "cat <<EOF\nit's\nEOF\nmake", None),
    (True, "cat sh<<EOF\nit's\nEOF\npytest", None),
    (True, '((x=1<<BITS))\nnpm test\nBITS', None),
    (True, '(( x = (1 << BITS) ))\nnpm test\nBITS', None),
    (True, 'bash<<EOF\nnpm test\nEOF', None),
    (True, 'ls && bash <<EOF\nmake\nEOF', None),
    (True, 'sudo -u deploy bash <<EOF\nmake\nEOF', None),
    (True, 'docker exec -i app sh <<EOF\nmake\nEOF', None),
    (True, 'command bash <<EOF\nmake\nEOF', None),
    (True, 'n=$((1 + $(make -s count)))', None),
    (True, 'n="$((1 + $(make -s count)))"', None),
    (True, 'echo "$((1 + $(make)))"', None),
    (True, 'echo "$(( $(make) + 1 ))"', None),
    (True, 'echo "$(( `make` + 1 ))"', None),
    (False, "n=$(( $(cat <<'EOF'\nmake\nEOF\n) + 1 ))", None),
    (False, "n=$(( `cat <<'EOF'\nmake\nEOF\n` + 1 ))", None),
    (True, "n=$(( $(bash <<'EOF'\nmake\nEOF\n) + 1 ))", None),
    (True, "n=$(( $(cat <<'EOF'\ndata\nEOF\npytest) + 1 ))", None),
    (True, 'echo "(( \'$(make)\' )) $((1))"', None),
    (True, 'echo "$((1)) (( \'`make`\' ))"', None),
    (False, "bash <<'OUT'\nn=$(( $(cat <<'EOF'\nmake\nEOF\n) + 1 ))\nOUT", None),
    (True, "bash <<'OUT'\nn=$(( $(bash <<'EOF'\nmake\nEOF\n) + 1 ))\nOUT", None),
    (False, "bash <<'OUT'\nn=$(( `cat <<'EOF'\nmake\nEOF\n` + 1 ))\nOUT", None),
    (False, "n=$(( $(bash <<'EOF'\ncat <<'INNER'\nmake\nINNER\nEOF\n) + 1 ))", None),
    (True, "bash <<'OUT'\nn=$(( $(cat <<'EOF'\ndata\nEOF\npytest) + 1 ))\nOUT", None),
    (False, 'echo "$(( $(cat <<\'EOF\'\n"\nmake\nEOF\n) + 1 ))"', None),
    (False, 'bash <<\'OUT\'\necho "$(( $(cat <<\'EOF\'\n"\nmake\nEOF\n) + 1 ))"\nOUT', None),
    (False, 'echo "$(( $(bash <<"EOF"\nmake\nEOF\n) + 1 ))"', None),
    (True, 'n="$(( $(ba\\\nsh <<\'EOF\'\nmake\nEOF\n) + 1 ))"', None),
    (True, 'n="$(( $(command -\\\np -- bash <<\'EOF\'\nmake\nEOF\n) + 1 ))"', None),
    (True, 'n="$(( `ba\\\nsh <<\'EOF\'\nmake\nEOF\n` + 1 ))"', None),
    (False, 'n="$(( $(ca\\\nt <<\'EOF\'\nmake\nEOF\n) + 1 ))"', None),
    (True, 'n="$(( $(ba\\\\\nsh <<\'EOF\'\nmake\nEOF\n) + 1 ))"', None),
    (False, "cat <<E\ntext\nE\nmake; echo '", None),
    (True, "cat <<E\nit's\nE\nmake", None),
    (True, 'ls && sh<<E\nmake\nE', None),
    (False, 'ls && cat dash<<E\nmake\nE', None),
    (True, 'bash -s x\\;cat sh<<E\nmake\nE', None),
    (True, "bash -s '" + "x" * 110 + ";cat sh arg' <<E\nmake\nE", None),
    (True, "bash -s " + "x" * 110 + " cat " + "x" * 92 + " sh<<E\nmake\nE", None),
    (True, "'\\cat' sh<<E\nmake\nE", None),
    (True, "bash -s ${fixture:-x;cat sh arg} <<E\nmake\nE", None),
    (True, "bash -s ${fixture:-" + "x" * 110 + ";cat sh arg} <<E\nmake\nE", None),
    (True, "echo it's\ncat > n <<'E'\nmake", None),
    (True, "echo it's\necho <<'E'\nmake\nE", None),
    (True, "cat <<D\ntext\nD\nbash <<'E'\necho 'broken\nE\nmake", None),
    (True, "make; echo $'`ignored`'; echo '", None),
    (True, 'make; echo "\\$(ignored)"; echo \'', None),
    (True, "cat <<EOF\nmake\nit's", None),
    (True, "make; cat <<EOF; echo '\n$(ignored)", None),
    (True, "bash <<'EOF'\necho 'broken\nEOF\nmake", None),
    (False, "bash <<'EOF'\necho 'broken\nEOF\n'make'", None),
    (False, "bash <<'EOF'\necho 'broken\nEOF\nmake; echo '", None),
    (False, "bash <<'EOF'\ncat <<DATA\nmake\nDATA\nEOF", None),
    (True, "bash -c $'make\\n'", None),
    (False, "echo " + "x" * 95 + "\ncat sh<<E\nmake\nE", None),
    (True, "bash -s ${fixture:-" + "x" * 110 + "\ncat sh arg} <<E\nmake\nE", None),
    (False, "echo " + "x" * 95 + "\ntrue && cat sh<<E\nmake\nE", None),
    (True, r"bash -c $'echo \'done\'; make'", None),
    (False, r"""bash -lc $'echo \'"x; make"\''""", None),
    (False, r"""bash -c $'echo \"foo; make\"'""", None),
    (False, "bash ./script.sh <<'EOF'\nmake\nEOF", None),
    (False, "sh orchard <<'EOF'\nmake\nEOF", None),
    (False, "/bin/dash /orchard/run arg <<'EOF'\nmake\nEOF", None),
    (False, "zsh -- tools/run.zsh <<'EOF'\nmake\nEOF", None),
    (False, "true && bash ./script.sh -s <<'EOF'\nmake\nEOF", None),
    (False, "bash orchard<<E\nmake\nE", None),
    (True, "sh <<'EOF'\nmake\nEOF", None),
    (True, "bash <<'EOF'\nmake\nEOF", None),
    (True, "dash <<'EOF'\nmake\nEOF", None),
    (True, "zsh <<'EOF'\nmake\nEOF", None),
    (True, "bash -s ./script.sh <<'EOF'\nmake\nEOF", None),
    (True, "bash -es arg <<'EOF'\nmake\nEOF", None),
    (True, "bash - <<'EOF'\nmake\nEOF", None),
    (True, "bash -- <<'EOF'\nmake\nEOF", None),
    (True, "sh /dev/stdin <<'EOF'\nmake\nEOF", None),
    (True, "bash /dev/fd/0 <<'EOF'\nmake\nEOF", None),
    (True, "dash /proc/self/fd/0 <<'EOF'\nmake\nEOF", None),
    (True, "bash -o pipefail <<'EOF'\nmake\nEOF", None),
    (True, "bash -c cat <<'EOF'\nmake\nEOF", None),
    (True, "bash $file <<'EOF'\nmake\nEOF", None),
    (True, "bash 'orchard' <<'EOF'\nmake\nEOF", None),
    (True, "bash -s x\\;bash orchard <<'EOF'\nmake\nEOF", None),
    (True, "bash 0<<E\nmake\nE", None),
    (True, "bash ./test.sh <<E\ndata\nE", None),
    (True, "bash orchard <<E\ndata\nE\npytest", None),
    (True, "bash orchard <<E-more\npayload\nE-more\nmake\nE", None),
    (True, "bash orchard <<E\nmake\nE \nE", None),
    (True, "bash orchard <<E\nmake\n\tE", None),
    (True, "bash orchard <<-E\nmake\n\tE ", None),
    (True, "bash orchard <<E <<F\nmake\nE\npayload\nF", None),
    (True, "bash -s <<E && bash orchard <<F\npayload\nE\nmake\nF", None),
    (True, "bash -s >| bash orchard <<E\nmake\nE", None),
    (True, "bash -s >& bash orchard <<E\nmake\nE", None),
    (False, "bash orchard <<-'E' \nmake\n\tE", None),
    (False, "bash orchard <<E\nmake\nE\nE ", None),
    (False, "true | bash orchard <<E\nmake\nE", None),
    (True, "bash -c true <<OUTER\nbash orchard <<true\nOUTER\nmake\ntrue", None),
    (True, "bash -s 3<<A <<B\nbash orchard <<B\nA\nmake\nB", None),
    (True, "bash -s <& bash orchard <<E\nmake\nE", None),
    (False, "bash orchard <<B\nA\nmake\nB", None),
    (False, "true\nbash orchard <<B\nA\nmake\nB", None),
    (True, "bash orchard <<E\ndata\nE\nvalue=$'it\\'s'\nmake", None),
    (False, "cat <<E\ndata\nE\nvalue=$'it\\'s'\nmake", None),
    (False, "bash orchard <<E\nmake\nE\nvalue=$'it\\'s'", None),
)


MENTIONS = [
    *[script for expected, script, _ in CHECK_COMMAND_CASES if not expected],
    "grep -rn pytest .", "rg 'npm test' src | head", "git grep -n build", "find . -name tests -type d", "cat tests/test_agents.py | tail -5", "ls build", "cd tests",
    "mkdir -p build && cd build", "rm -rf build", "echo running tests", "test -f package.json", "if [ -f build ]; then echo yes; fi", "[[ -d tests ]] || exit 1",
    "git add -A && git commit -m 'Fix the build\n\nnpm test passes now'", 'git commit -m "$(cat <<\'EOF\'\nFix it\n\nRun the tests with make\nEOF\n)"', "# run the tests\nls", "ls  # then make",
    "cat > notes.md <<'EOF'\npytest\nnpm test\nEOF\nls", "python3 - <<-END\n\tprint('x')\n\tmake\n\tEND", "which pytest", "command -v pytest", "pip install pytest", "npm install --save-dev jest",
    "python3 -m pip install pytest", "brew install make", "for f in tests/*.py; do wc -l $f; done", "find . -name '*.py' | xargs grep -l pytest", "time sudo grep make /var/log/x", "node gen.js > build/out.txt 2>&1",
    "ps aux | grep vitest", "echo \"it's\" && grep 'make' x", "sed -n 1,5p tests/a.py", "echo a\\;make", "protest", "ls -la", "",
    "/usr/bin/grep -rn pytest .", "cat $(pwd)/tests/test_a.py", "cd app && \\\n  grep -rn pytest .", "rtk grep -rn pytest .",
    "source ~/.zshrc", ". ./env.sh && echo hi", "rsync -av build/ host:/srv/www", "scp build/out.tgz host:/srv/www", "timeout 1.5 cat tests/x", "uv pip install pytest", "uv add pytest", "echo $((1+1)) test", "git commit -m \"don't\" && cat <<EOF > x\nmake\nEOF",
    "git commit -m \"$(cat <<'EOF'\nit's a \"build\"; make\n  EOF\n)\"", "ssh host <<EOF\nmake\nEOF",
    "grep -m 1 pytest log.txt", ".venv/bin/python3.12 -m pip install pytest", "git commit -m \"it's $(cat <<'EOF'\nmake\nEOF\n)\"", "cat sh.md <<'EOF'\nmake\nEOF",
    "git commit -m \"Fix\n\nCloses #12\" && cat > n.md <<'EOF'\nmake\nEOF", "git commit -m \"Fix\n\nMore\" && cat <<'EOF' > \"$f\"\nmake\nEOF",
    "git commit -m \"Fix\n\nCloses #27\" && git push && gh pr create --body \"$(cat <<'EOF'\nmake the build pass\nEOF\n)\"",
    "git commit -F - <<'EOF'\nDon't break it\nEOF\ngh pr create --body \"$(cat <<'EOF'\nmake\nEOF\n)\"", "bash scripts/x.sh\ncat > n.md <<'EOF'\nmake\nEOF",
    "git commit -m \"$(cat <<'EOF'\nmsg\nEOF\n)\" && echo \"x\" && cat > a <<'EOF'\nmake \"it\"\nEOF", "gh pr create --body \"$(cat <<'A'\nx\nA\ncat <<'B'\nmake\nB\n)\"",
    "gh pr create --body \"$(cat <<'EOF'\nx\nEOF\n | sed 's/a/b/')\" && cat > n.md <<'EOF'\nmake \"it\"\nEOF"]


RUNS = [
    *[script for expected, script, _ in CHECK_COMMAND_CASES if expected],
    "ssh build.example && pytest", 'npm ls "$(pytest)"',
    "wait pytest", "wait make", "sleep make", "exit tests/env.sh", "exit $build", 'return "$test"', "exit $(make test)",
    "pytest", "npm test", "npm run build", "npm run test:unit -- --watch=false", "go test ./...", "make", "python3 -m pytest", "python3 tests/test_agents.py", "npx jest", "./gradlew build", "uv run pytest",
    "/opt/homebrew/bin/pytest -q", "'./my tools/../pytest'x; tsc", "cd app && pytest", "cd app; CI=1 NODE_ENV='a b' npm test", "(cd app && npm run lint)", "if ! npm test; then echo no; fi", "time make -j8", "timeout 60 pytest -x",
    "sudo make", "env CI=1 pytest", "npm \\\n  test", "pytest 2>&1 | tail -20", "grep -c x y || make", "ls tests && pytest", "bash -c \"cd app && npm test\"", "/bin/zsh -lc 'pytest -q'", "git ls-files '*.js' | xargs eslint",
    "out=\"$(npm test 2>&1)\"; echo \"$out\"", "out=$(pytest -q)", "cat > t.py <<EOF\nx\nEOF\npytest t.py", "cat <<< hello && make", "\"pytest\" -q", "ls\npytest", "pytest & wait", "bash scripts/test.sh", "./build.sh", "cat <<< hello\nmake", "rtk npm test",
    "pytest -k add", "go test -run remove ./...", "make install", "mvn clean install", "mvn install", "timeout 1.5 pytest", "echo 'use <<X'\nnpm test", "ls # see <<EOF\nmake", "cat <<< make\nmake", "echo $((1 << N))\npytest",
    "bash <<EOF\nnpm test\nEOF", "bash -o pipefail -c 'npm test'", "bash -eo pipefail -c \"npm test | tail\"", "python3 -m unittest tests.test_a", "pytest -m smoke",
    "cat <<EOF\nx\nEOF\npytest; cat <<EOF\nmake", "echo '<<EOF'\nmake\nEOF", "ls # see <<EOF\nmake\nEOF", "echo $((1 << N))\npytest\nN", "cat <<EOF\nmake"]


def test_a_check_counts_only_when_it_runs():
    assert [c for c in MENTIONS if agents._runs_check(c)] == [], "these only mention a check"
    assert [c for c in RUNS if not agents._runs_check(c)] == [], "these run one"


def test_shell_quote_boundary():
    import shell

    assert shell.COMMAND == 200_000
    text = "make '".ljust(shell.COMMAND, "a")
    assert not agents._runs_check(text[:-1])
    assert not agents._runs_check(text)
    assert agents._runs_check(text + "'")
    assert not agents._runs_check(" " * shell.COMMAND + "make")
    assert agents._runs_check("bash orchard <<E\nmake")
    assert not agents._runs_check("bash " + "x" * 94 + " <<E\nmake\nE")
    assert not agents._runs_check("bash " + "x" * 95 + " <<E\nmake\nE")
    assert agents._runs_check("  bash " + "x" * 93 + " <<E\nmake\nE")
    assert agents._runs_check("bash ./script.sh <<'EOF'\nmake\nEOF\n" + " " * shell.COMMAND)


LONG_COMMAND_PIECES = (
    "a ", "\\\"", "cat <<A\n", "sh -c '", 'sh -c "$(', "a;", "A=1 ", "> ", " ", "-", "#", "\\\n", "$((", "sh ", "sh -a", "<<A ", "A\n<<A", "(", "`", "'", '"', "'\"", "'<<A' ", '"a$(',
    "$'", "$'\\", "$'a'", "((", "(( 1 << A ", "(( (1) ", "bash<<A ", "cat sh<<A ", "<<\\A ", ";#", "sh<<A\nA\n", "cat sh<<A\nA\n",
)


def test_a_huge_command_is_read_quickly():
    for piece in LONG_COMMAND_PIECES:
        for start in ("", "'", '"'):
            with within(1):
                runs = agents._runs_check("make x " + start + piece * (2_000_000 // len(piece)) + "\nA")
                comment_runs = agents._runs_check("# make\n" + start + piece * (2_000_000 // len(piece)))
            assert runs is True, (piece, start)
            assert comment_runs is False, (piece, start)


def test_direct_checks():
    import shell

    runs = [["python3", "-m", "pytest"], ["npm", "run", "build"], ["make", "install"],
            ["/a b/pytest", "-q"], ["runner", "x" * 199_986, "pytest"],
            ["pytest", "-c", "/orchard/demo/pytest.ini"], ["pytest", "-c", "settings.ini"],
            ["runner", "-c", "settings.ini", "build"]]
    mentions = [["python", "-m", "pip", "install", "pytest"], ["npm", "install", "jest"],
                ["grep", "-c", "pytest"], ["printf", "data\npytest", "data;pytest"],
                ["pytest -q"], ["runner", " pytest "], ["runner", "data;pytest"],
                ["bash -c", "pytest"], ["./bash -c", "pytest"], ["other-sh", "-c", "pytest"],
                ["runner", "-c", "npm test"], ["runner", "-lc", "pytest"],
                ["env", "bash", "-nc", "pytest"], ["runner", "x" * 199_987, "pytest"],
                ["runner", *[""] * 200_000, "pytest"], ["source", "", "pytest"]]
    runs.extend(argv for expected, _, argv in CHECK_COMMAND_CASES if expected and argv is not None)
    mentions.extend(argv for expected, _, argv in CHECK_COMMAND_CASES if not expected and argv is not None)
    runs.extend([
        ["sudo", "/usr/bin/ssh", "build.example", "make", "test"],
        ["env", "/opt/python3.12", "-IBumpytest"],
        ["python3", "-W", "ignore", "-Xdev", "-m", "pytest"],
        ["python3", "-BWignore", "-X", "dev", "test.py"],
        ["python3", "-W", "-m", "test.py"],
        ["python3", "--check-hash-based-pycs", "always", "--", "tests/test_agents.py"],
        ["python3", "-m", "pytest", "-c", "settings.ini"],
        ["python3", "-m", "pytest", "install"],
        ["python3", "tests/test_agents.py", "install"],
        ["python3", "-" + "B" * 199_981, "-m", "pytest"],
    ])
    mentions.extend([
        ["sudo", "/usr/bin/ssh", "build.example"],
        ["python3", "-B", "-c", "build=1/0"], ["python3", "-B", "-c", "build=1"],
        ["python3", "-c", "raise SystemExit(1)", "pytest"], ["python3", "-c", "pass", "pytest"],
        ["python3", "-", "build"], ["python3", "tool.py", "pytest"], ["python3", "-m", "tool", "build"],
        ["python3", "-Bucbuild=1", "pytest"],
        ["python3", "-W", "pytest", "tool.py"], ["python3", "-Xbuild", "tool.py"],
        ["python3", "-m", "tool", "pytest"], ["python3", "--", "-", "pytest"],
        ["python3", "-m", "pytest..x"], ["python3", "-m", "pytest -q"],
        ["python3", "--check-hash-based-pycs", "pytest", "test.py"],
        ["python3", "-BZ", "pytest"], ["python3", "--unknown", "pytest"], ["python3", "-V", "pytest"],
        ["python3", ""], ["python3", "", "pytest"], ["python3", "test data.py", "pytest"],
        ["python3", "-m", "", "pytest"], ["python3", "-W", "", "pytest"],
        ["python3", "-X", " ", "pytest"], ["python3", "--", "", "pytest"],
        ["python3", "-" + "B" * 199_982, "-m", "pytest"],
        *[["python3", option] for option in ("-B", "-m", "-W", "-X", "--check-hash-based-pycs", "--")],
    ])
    assert all(agents._runs_check(c) for c in ("bash -nc 'pytest'", "bash -o pipefail -c 'npm test'",
                                               'bash -eo pipefail -c "npm test | tail"'))
    for expected, commands in ((True, runs), (False, mentions)):
        for words in commands:
            summary = [word[:55] for word in words[:6]]
            assert shell._checks_words(words, direct=True) is expected, (expected, summary, len(words))
