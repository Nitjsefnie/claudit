/* What write commands put on disk; one with an unknown option names nothing. */
#include "sh.h"

static const sh_words nothing = {NULL, 0, 0};

static sh_words last(sh_words words)
{
    return sh_slice(words, words.n - (words.n > 0), words.n);
}

static sh_words only(sh_words words)
{
    return words.n == 1 ? words : nothing;
}

static sh_words named(sh_ctx *cx, sh_str name)
{
    sh_words words = {NULL, 0, 0};
    SH_PUSH(cx, words, sh_new_word(cx, name, 1));
    return words;
}

/* ---- one rule per command -------------------------------------------------- */

static sh_words ln_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words directories = sh_values(cx, args, "-t --target-directory");
    if (directories.n > 0)
        return args->operands.n == 0 || sh_given(args, "-T --no-target-directory") ? nothing : last(directories);
    return args->operands.n >= 2 ? last(args->operands) : nothing;
}

static sh_words all_operands(sh_ctx *cx, const sh_args *args)
{
    (void)cx;
    return args->operands;
}

/* `host:path` and `user@host:path`. */
static int remote_path(sh_str path)
{
    Py_ssize_t colon = sh_chr(path, 0, ':'), slash = sh_chr(path, 0, '/');
    if (colon == 0)
        colon = sh_chr(path, 1, ':');
    return colon > 0 && (slash < 0 || colon < slash) && !sh_windows_absolute(path);
}

static sh_words rsync_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words destination = last(args->operands);
    (void)cx;
    if (args->operands.n < 2 || sh_given(args, "-n --dry-run") || remote_path(destination.v[0]->text))
        return nothing;
    return destination;
}

static sh_words tar_targets(sh_ctx *cx, const sh_args *args)
{
    if (!sh_given(args, "-x --extract --get")
        || sh_given(args, "-c -t -r -u --create --list --append --update -O --to-stdout"))
        return nothing;
    return only(sh_values(cx, args, "-C --directory"));
}

static sh_words unzip_targets(sh_ctx *cx, const sh_args *args)
{
    if (args->operands.n == 0 || sh_given(args, "-l -v -t -p -c -Z -z"))
        return nothing;
    return only(sh_values(cx, args, "-d"));
}

/* The last segment of a URL's path; nothing for text that is no URL. */
static sh_words url_name(sh_ctx *cx, sh_str url)
{
    PyObject *text = sh_object(url), *scheme, *host, *path;
    sh_str name;
    if (text == NULL)
        SH_FAIL(cx);
    Py_XSETREF(cx->held, PyObject_CallOneArg(sh_urlsplit, text));
    Py_DECREF(text);
    if (cx->held == NULL) {
        if (!PyErr_ExceptionMatches(PyExc_ValueError))
            SH_FAIL(cx);
        PyErr_Clear();
        return nothing;
    }
    if (!PyTuple_Check(cx->held) || PyTuple_GET_SIZE(cx->held) != 5
        || !PyUnicode_Check(scheme = PyTuple_GET_ITEM(cx->held, 0))
        || !PyUnicode_Check(host = PyTuple_GET_ITEM(cx->held, 1))
        || !PyUnicode_Check(path = PyTuple_GET_ITEM(cx->held, 2))) {
        PyErr_SetString(PyExc_TypeError, "urlsplit() must return five strings");
        SH_FAIL(cx);
    }
    name = sh_text(cx, path);
    if (PyUnicode_GET_LENGTH(scheme) == 0
        || (PyUnicode_GET_LENGTH(host) == 0
            && !(PyUnicode_EqualToUTF8(scheme, "file") && sh_starts(name, "/"))))
        return nothing;
    name = sh_basename(name);
    return name.n == 0 || sh_in(name, ". ..") ? nothing : named(cx, name);
}

static sh_words curl_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words outputs = last(sh_values(cx, args, "-o --output"));
    if (args->operands.n != 1)
        return nothing;
    if (outputs.n > 0 || !sh_given(args, "-O --remote-name"))
        return outputs;
    return url_name(cx, args->operands.v[0]->text);
}

static sh_words wget_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words outputs = last(sh_values(cx, args, "-O"));
    if (args->operands.n != 1)
        return nothing;
    return outputs.n > 0 ? outputs : url_name(cx, args->operands.v[0]->text);
}

static sh_words worktree_targets(sh_ctx *cx, const sh_args *args)
{
    (void)cx;
    return args->operands.n > 0 ? sh_slice(args->operands, 0, 1) : nothing;
}

static sh_words clone_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words paths = args->operands;
    sh_str name;
    if (paths.n >= 2)
        return sh_slice(paths, 1, 2);
    if (paths.n == 0 || !paths.v[0]->literal)
        return nothing;
    name = paths.v[0]->text;
    while (name.n > 0 && name.p[name.n - 1] == '/')
        name.n--;
    name = sh_basename(name);
    if (name.n >= 4 && sh_is(sh_from(name, name.n - 4), ".git"))
        name.n -= 4;
    if (name.n == 0 || sh_chr(name, 0, '*') >= 0 || sh_chr(name, 0, '?') >= 0 || sh_chr(name, 0, '[') >= 0)
        return nothing;
    return named(cx, name);
}

static sh_words init_targets(sh_ctx *cx, const sh_args *args)
{
    static const Py_UCS4 dot[] = {'.'};
    const sh_str here = {dot, 1};
    return args->operands.n == 0 ? named(cx, here) : only(args->operands);
}

static sh_words restore_targets(sh_ctx *cx, const sh_args *args)
{
    (void)cx;
    if (sh_given(args, "-p --patch") || (sh_given(args, "-S --staged") && !sh_given(args, "-W --worktree")))
        return nothing;
    return args->operands;
}

static sh_words compiler_targets(sh_ctx *cx, const sh_args *args)
{
    return sh_given(args, "--version --help -fsyntax-only") ? nothing : last(sh_values(cx, args, "-o"));
}

static sh_words pdftotext_targets(sh_ctx *cx, const sh_args *args)
{
    (void)cx;
    return args->operands.n == 2 ? sh_tail(args->operands, 1) : nothing;
}

static sh_words initdb_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words directories = sh_values(cx, args, "-D --pgdata");
    if (sh_given(args, "-s --show") || directories.n + args->operands.n != 1)
        return nothing;
    return directories.n > 0 ? directories : args->operands;
}

static sh_words rustfmt_targets(sh_ctx *cx, const sh_args *args)
{
    sh_words emitted = sh_values(cx, args, "--emit");
    Py_ssize_t i;
    if (sh_given(args, "--check"))
        return nothing;
    for (i = 0; i < emitted.n; i++)
        if (!sh_is(emitted.v[i]->text, "files"))
            return nothing;
    return args->operands;
}

static sh_words perl_targets(sh_ctx *cx, const sh_args *args)
{
    (void)cx;
    if (!sh_given(args, "-i") || sh_given(args, "-c"))
        return nothing;
    /* Without -e the first operand is the program. */
    return sh_tail(args->operands, sh_given(args, "-e -E") ? 0 : 1);
}

/* ---- the commands ---------------------------------------------------------- */

typedef struct {
    const char *names;
    sh_words (*targets)(sh_ctx *cx, const sh_args *args);
    sh_modes modes;
} writer;

static const writer writers[] = {
    {"ln", ln_targets,
     {"sfnviLPT", "--symbolic --force --no-dereference --verbose --interactive --logical --physical "
                  "--no-target-directory",
      "-t --target-directory -S --suffix", "--backup"}},
    {"touch", all_operands,
     {"acmh", "--no-create --no-dereference", "-d -t -r --date --reference --time", ""}},
    {"rsync", rsync_targets,
     {"avzrlptgoDHAXSnqhcIRLuKkOWx",
      "--archive --verbose --recursive --compress --delete --delete-excluded --progress --partial "
      "--checksum --dry-run --relative --links --copy-links",
      "--exclude --include --exclude-from --include-from --filter -f -e --rsh --rsync-path --chmod "
      "--chown --bwlimit", ""}},
    {"tar", tar_targets,
     {"xzjJvpfctrukOm",
      "--extract --get --create --list --append --update --gzip --bzip2 --xz --verbose --to-stdout",
      "-f --file -C --directory --strip-components", ""}},
    {"unzip", unzip_targets, {"oqnufjCLlvtpcZz", "", "-d -P -x", ""}},
    {"curl", curl_targets,
     {"fsSLOkvI", "--fail --silent --show-error --location --remote-name --insecure --verbose --head",
      "-o --output --connect-timeout --max-time --retry -H --header -A --user-agent -u --user -X "
      "--request", ""}},
    {"wget", wget_targets, {"qcv", "--quiet --continue --verbose", "-O", ""}},
    {"gcc g++ cc clang clang++", compiler_targets,
     {"cSEsv", "-Wall -Wextra -Werror -pedantic -pthread -shared -static -fPIC -fsyntax-only --version -Q",
      "-o -I -D -U -L -l -x -include -isystem -std", "-g -O --help"}},
    {"pdftotext", pdftotext_targets,
     {"", "-layout -raw -nopgbrk -htmlmeta -bbox -bbox-layout -q",
      "-f -l -opw -oupw -upw -enc -eol -r -x -y -W -H", ""}},
    {"initdb", initdb_targets,
     {"dknsW", "--debug --no-clean --no-sync --data-checksums --no-locale --show",
      "-D --pgdata -U --username -A --auth --auth-local --auth-host -E --encoding --locale "
      "--locale-provider --icu-locale --icu-rules --builtin-locale --lc-collate --lc-ctype "
      "--lc-messages --lc-monetary --lc-numeric --lc-time --pwfile -X --waldir", ""}},
    {"rustfmt", rustfmt_targets,
     {"qv", "--quiet --verbose --check --files-with-diff",
      "--config --config-path --edition --emit --style-edition", ""}},
    {"perl", perl_targets, {"pnwWlc0", "", "-e -E -I -M -m -F", "-i"}},
    {NULL, NULL, {NULL, NULL, NULL, NULL}}};

/* Subcommands, by the words before their options. */
static const writer venv = {
    "-m venv", all_operands,
    {"", "--system-site-packages --symlinks --copies --clear --upgrade --without-pip --upgrade-deps", "", ""}};
static const writer worktree_add = {
    "worktree add", worktree_targets,
    {"fq", "--force --detach --checkout --lock --no-track --guess-remote --overwrite --orphan --bare "
           "--quiet --verbose",
     "-b -B --prefix --reason", "--track"}};
static const writer git_writers[] = {
    {"clone", clone_targets,
     {"lsnq",
      "--local --no-hardlinks --shared --no-checkout --bare --mirror --quiet --verbose --progress "
      "--no-single-branch --no-tags --sparse --dissociate --also-filter-submodules",
      "-c -b -B --branch -o --origin --template --reference -u --upload-pack --depth --deepen -j --jobs "
      "--filter --bundle-uri --separate-git-dir --ref-format --server-option --shallow-exclude "
      "--shallow-since",
      "--recurse-submodules"}},
    {"init", init_targets,
     {"q", "--quiet --bare", "-b -B --initial-branch --template --separate-git-dir", "--shared"}},
    {"restore", restore_targets,
     {"SWpq",
      "--staged --worktree --patch --quiet --pathspec-file-nul --ours --theirs --merge --ignore-unmerged",
      "-s --source --pathspec-from-file --conflict", ""}},
    {NULL, NULL, {NULL, NULL, NULL, NULL}}};
static const sh_modes checkout_modes = {
    "fpq", "--force --patch --quiet --ours --theirs --detach", "-b -B --conflict", ""};

static const writer *find_writer(const writer *table, sh_str name)
{
    for (; table->names != NULL; table++)
        if (sh_in(name, table->names))
            return table;
    return NULL;
}

static sh_words run_writer(sh_ctx *cx, const writer *rule, sh_words args)
{
    sh_args parsed;
    return sh_options(cx, args, &rule->modes, &parsed) ? rule->targets(cx, &parsed) : nothing;
}

/* `git checkout … -- PATH…`; without the `--` an operand may be a branch. */
static sh_words checkout_targets(sh_ctx *cx, sh_words args)
{
    sh_args parsed;
    Py_ssize_t i = 0;
    while (i < args.n && !sh_is(args.v[i]->text, "--"))
        i++;
    if (i == args.n || !sh_options(cx, sh_slice(args, 0, i), &checkout_modes, &parsed)
        || sh_given(&parsed, "-p --patch"))
        return nothing;
    return sh_tail(args, i + 1);
}

static sh_words file_sinks(sh_ctx *cx, sh_words targets)
{
    sh_words sinks = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < targets.n; i++)
        if (sh_file_sink(targets.v[i]))
            SH_PUSH(cx, sinks, targets.v[i]);
    return sinks;
}

/* args starts with the two words that name rule's subcommand. */
static int subcommand(sh_words args, const char *first, const char *second)
{
    return args.n >= 2 && sh_is(args.v[0]->text, first) && sh_is(args.v[1]->text, second);
}

static sh_words git_targets(sh_ctx *cx, sh_words args)
{
    const writer *rule;
    if (subcommand(args, "worktree", "add"))
        return run_writer(cx, &worktree_add, sh_tail(args, 2));
    if (args.n == 0)
        return nothing;
    if (sh_is(args.v[0]->text, "checkout"))
        return checkout_targets(cx, sh_tail(args, 1));
    rule = find_writer(git_writers, args.v[0]->text);
    return rule == NULL ? nothing : run_writer(cx, rule, sh_tail(args, 1));
}

/* A command whose written files its operands tell. */
int sh_writes_targets(sh_str command)
{
    return find_writer(writers, command) != NULL || sh_in(command, "git python python3");
}

/* The files and directories command names as written, known or not. */
sh_words sh_write_targets(sh_ctx *cx, sh_str command, sh_words args)
{
    const writer *rule = find_writer(writers, command);
    sh_words targets = nothing;
    Py_ssize_t i;
    for (i = 0; i < args.n; i++)
        if (args.v[i]->op)
            return nothing;
    if (rule != NULL)
        targets = run_writer(cx, rule, args);
    else if (sh_is(command, "git"))
        targets = git_targets(cx, args);
    else if (sh_in(command, "python python3") && subcommand(args, "-m", "venv"))
        targets = run_writer(cx, &venv, sh_tail(args, 2));
    return file_sinks(cx, targets);
}

/* ---- what the path scan takes from a command ------------------------------- */

static int globs(sh_str text)
{
    Py_ssize_t i;
    for (i = 0; i < text.n; i++)
        if (sh_any(text.p[i], "*?["))
            return 1;
    return 0;
}

/* The directories mkdir makes and the template mktemp is given; a glob or an unknown option names none. */
static sh_words directory_targets(sh_ctx *cx, sh_str command, sh_words args)
{
    static const sh_modes mkdir_modes = {"pvZ", "--parents --verbose --context", "-m --mode", ""};
    static const sh_modes mktemp_modes = {"dqu", "--directory --quiet --dry-run", "-p", "--tmpdir"};
    int making = sh_is(command, "mkdir");
    sh_words made = {NULL, 0, 0};
    sh_args parsed;
    Py_ssize_t i;
    if ((!making && !sh_is(command, "mktemp"))
        || !sh_options(cx, args, making ? &mkdir_modes : &mktemp_modes, &parsed))
        return nothing;
    if (!making) {
        /* These print a name only, or place it below a directory the text need not give. */
        if (sh_given(&parsed, "-u --dry-run -p --tmpdir"))
            return nothing;
        parsed.operands = sh_slice(parsed.operands, 0, parsed.operands.n > 0);
    }
    for (i = 0; i < parsed.operands.n; i++)
        if (!globs(parsed.operands.v[i]->text))
            SH_PUSH(cx, made, parsed.operands.v[i]);
    return made;
}

/* The words before the `--` that starts git's own arguments in `gh repo clone`. */
sh_words sh_clone_operands(sh_str command, sh_words args)
{
    Py_ssize_t i = 0;
    if (!sh_is(command, "gh") || !subcommand(args, "repo", "clone"))
        return args;
    while (i < args.n && !sh_is(args.v[i]->text, "--"))
        i++;
    return sh_slice(args, 0, i);
}

/* What command creates by its own operands; a word a run would complete leaves the others uncertain. */
sh_words sh_created(sh_ctx *cx, sh_str command, sh_words args)
{
    sh_words made = directory_targets(cx, command, args);
    int clones = sh_is(command, "gh") && subcommand(args, "repo", "clone");
    Py_ssize_t i;
    if (made.n > 0)
        return made;
    if (clones)
        args = sh_tail(sh_clone_operands(command, args), 2);
    for (i = 0; i < args.n; i++)
        if (!args.v[i]->literal)
            return nothing;
    return clones ? file_sinks(cx, run_writer(cx, &git_writers[0], args)) : sh_write_targets(cx, command, args);
}

/* A short extension ends the text, or its last line's text. */
static int has_extension(sh_str text)
{
    Py_ssize_t from;
    int again;
    for (again = 0; again < 2; again++) {
        for (from = text.n; from > 0 && text.n - from <= 8 && sh_name_char(text.p[from - 1]); from--)
            ;
        if (from > 0 && from < text.n && text.n - from <= 8 && text.p[from - 1] == '.')
            return 1;
        if (text.n == 0 || text.p[text.n - 1] != '\n')
            return 0;
        text.n--;
    }
    return 0;
}

/* The text holds a separator or an extension; `grep TODO notes.md` names one file. */
static int path_shaped(sh_str text, int windows)
{
    if (text.n == 0 || text.p[0] == '-' || sh_in(text, ". .. *") || globs(text))
        return 0;
    return sh_chr(text, 0, '/') >= 0 || (windows && sh_chr(text, 0, '\\') >= 0) || has_extension(text);
}

int sh_looks_like_path(sh_str text, int windows)
{
    return sh_windows_absolute(text) || path_shaped(text, windows);
}

/* The file operands of a command that reads or tees, its options and pattern left out. */
sh_words sh_operand_paths(sh_ctx *cx, sh_str command, sh_words args, int windows)
{
    /* Before their files these take a pattern or a program. */
    int pattern = sh_in(command, "grep egrep fgrep rg ag awk jq");
    sh_words paths = {NULL, 0, 0};
    Py_ssize_t i;
    if (sh_is(command, "sed")) {
        args = sh_sed_parts(cx, args).files;
        for (i = 0; i < args.n; i++)
            if (sh_literal_path(args.v[i]))
                SH_PUSH(cx, paths, args.v[i]);
        return paths;
    }
    for (i = 0; i < args.n; i++) {
        sh_str text = args.v[i]->text;
        if (sh_in(text, "-e -f --regexp --file -n --lines -c --bytes -m --max-count -A -B -C --after-context "
                        "--before-context --context --include --exclude --exclude-dir -d --delimiter -t")) {
            i++;
            continue;
        }
        if (sh_starts(text, "-"))
            continue;
        /* A path-shaped pattern is taken for a file: dropping it would lose more files than it invents. */
        if (pattern && !path_shaped(text, 0)) {
            pattern = 0;
            continue;
        }
        pattern = 0;
        if (sh_looks_like_path(text, windows))
            SH_PUSH(cx, paths, args.v[i]);
    }
    return paths;
}
