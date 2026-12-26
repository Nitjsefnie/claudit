/* What one command reads and writes, its cwd and names tracked as its segments run. */
#include "sh.h"

/* Chained assignments grow a value exponentially: bounds one expansion, and all of one call's, nested scans' too. */
#define MAX_EXPANSION_CHARS SH_MAX_COMMAND_CHARS
#define MAX_CALL_EXPANSION_CHARS (4 * MAX_EXPANSION_CHARS)
/* Tokens that nested walks and loop passes may add to the text's length. */
#define WALK_FLOOR 65536

/* ---- names ----------------------------------------------------------------- */

typedef struct {
    sh_str text;
    int blank;  /* a space splits it outside quotes */
    int globs;  /* a run would expand it further */
    Py_ssize_t evals;  /* the scan's when it was given, or -1 for an unknown one */
} value;

static sh_slot *name_slot(sh_ctx *cx, sh_scan *scan, sh_str name)
{
    Py_ssize_t before = scan->names.n;
    sh_slot *slot;
    sh_swap(cx, &cx->scope);
    slot = sh_insert(cx, &scan->names, NULL, name);
    if (scan->names.n > before)
        slot->name = sh_copied(cx, name);
    sh_swap(cx, &cx->scope);
    return slot;
}

/* The name holds something unknown. */
void sh_forget(sh_ctx *cx, sh_scan *scan, sh_str name)
{
    name_slot(cx, scan, name)->value = NULL;
}

static void forget_all(sh_ctx *cx, sh_scan *scan, sh_strs names)
{
    Py_ssize_t i;
    for (i = 0; i < names.n; i++)
        sh_forget(cx, scan, names.v[i]);
}

/* Forget the names the command sets; one but `unset` may give CDPATH a value. */
static void forget_set(sh_ctx *cx, sh_scan *scan, sh_str command, sh_words operands)
{
    sh_strs names = sh_reassigned_names(cx, command, operands, &scan->aliased);
    Py_ssize_t i;
    forget_all(cx, scan, names);
    for (i = 0; i < names.n; i++)
        scan->cdpath |= sh_is(names.v[i], "CDPATH") && !sh_is(command, "unset");
}

/* `$(( … ))` assigns names; only a text that holds one is looked through. */
void sh_forget_arithmetic(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    if (scan->shared->arithmetic)
        forget_all(cx, scan, sh_arithmetic_names(cx, words));
}

/* The name holds the value, whose text lasts as long as the scan; NULL for an unknown one. */
static void assign(sh_ctx *cx, sh_scan *scan, sh_str name, const value *given)
{
    sh_slot *slot = name_slot(cx, scan, name);
    sh_swap(cx, &cx->scope);
    slot->value = NULL;
    if (given != NULL) {
        slot->value = sh_alloc(cx, 1, sizeof(value));
        *(value *)slot->value = *given;
        ((value *)slot->value)->evals = scan->evals;
    }
    SH_PUSH(cx, scan->assigned, slot->name);
    sh_swap(cx, &cx->scope);
}

static value literal_value(sh_ctx *cx, sh_str text)
{
    value given = {text, 0, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < text.n; i++) {
        given.blank |= Py_UNICODE_ISSPACE(text.p[i]);
        given.globs |= sh_any(text.p[i], "`*?[");
    }
    sh_swap(cx, &cx->scope);
    given.text = sh_copied(cx, text);
    sh_swap(cx, &cx->scope);
    return given;
}

void sh_assign(sh_ctx *cx, sh_scan *scan, sh_str name, sh_str text)
{
    value given = literal_value(cx, text);
    assign(cx, scan, name, &given);
}

/* The name's value, or NULL when it is unknown. */
static const value *value_of(const sh_scan *scan, sh_str name)
{
    if (scan->aliased)
        return NULL;
    for (; scan != NULL && !scan->cut; scan = scan->outer) {
        const sh_slot *slot = sh_lookup(&scan->names, NULL, name);
        const value *held = slot != NULL ? slot->value : NULL;
        if (slot != NULL || scan->evals > 0)
            return held != NULL && held->evals == scan->evals ? held : NULL;
    }
    return NULL;
}

/* The command sets IFS, so a value may split at any character. */
static int splits_anywhere(const sh_scan *scan)
{
    static const Py_UCS4 ifs[] = {'I', 'F', 'S'};
    const sh_str name = {ifs, 3};
    for (; scan != NULL; scan = scan->outer)
        if (sh_lookup(&scan->names, NULL, name) != NULL)
            return 1;
    return 0;
}

/* ---- expansion ------------------------------------------------------------- */

/* The name of the `$NAME` or `${NAME}` at i, *end past it; an empty one for any other `$`. */
static sh_str reference(sh_str s, Py_ssize_t i, Py_ssize_t *end)
{
    int braced = i + 1 < s.n && s.p[i + 1] == '{';
    Py_ssize_t start = i + 1 + braced;
    for (i = start; i < s.n && sh_name_char(s.p[i]); i++)
        ;
    if (i == start || sh_digit(s.p[start]) || (braced && (i == s.n || s.p[i] != '}')))
        return sh_cut(s, start, start);
    *end = i + braced;
    return sh_cut(s, start, i);
}

/* The characters the word expands to, or -1 when a run decides. */
static Py_ssize_t expanded_size(const sh_scan *scan, const sh_word *word, int *changed, int *blank)
{
    sh_str source = word->expansion;
    Py_ssize_t i, end, size = 0;
    int splits = -1;
    *changed = *blank = 0;
    for (i = 0; i < source.n; i = end) {
        const value *held;
        sh_str name;
        end = i + 1;
        if (source.p[i] != '$') {
            if (sh_any(source.p[i], "`*?["))
                return -1;
            *changed |= source.p[i] == 0;
            *blank |= Py_UNICODE_ISSPACE(source.p[i]);
            size++;
            continue;
        }
        name = reference(source, i, &end);
        if (name.n == 0 || (held = value_of(scan, name)) == NULL || held->globs)
            return -1;
        if (word->unquoted) {
            if (splits < 0)
                splits = splits_anywhere(scan);
            if (splits || held->blank || held->text.n == 0)
                return -1;
        }
        *changed = 1;
        *blank |= held->blank;
        size += held->text.n;
    }
    return size;
}

/* The word with its variables replaced; 0, out unset, when only a run tells. *blank is -1 for text of the word. */
static int expand(sh_ctx *cx, sh_scan *scan, const sh_word *word, sh_str *out, int *blank)
{
    sh_str source = word->expansion;
    Py_ssize_t size, i, end, n = 0;
    Py_UCS4 *text;
    int changed;
    *blank = -1;
    if (word->tilde)
        return 0;
    if (word->literal) {
        *out = word->text;
        return 1;
    }
    if (cx->expanded > MAX_CALL_EXPANSION_CHARS || (size = expanded_size(scan, word, &changed, blank)) < 0)
        return 0;
    if (!changed) {
        *blank = -1;
        *out = source;
        return 1;
    }
    if (size > MAX_EXPANSION_CHARS || (cx->expanded += size) > MAX_CALL_EXPANSION_CHARS)
        return 0;
    text = sh_alloc(cx, size, sizeof(Py_UCS4));
    for (i = 0; i < source.n; i = end) {
        end = i + 1;
        if (source.p[i] == '$') {
            sh_str part = value_of(scan, reference(source, i, &end))->text;
            if (part.n > 0)
                memcpy(text + n, part.p, (size_t)part.n * sizeof(Py_UCS4));
            n += part.n;
        }
        else
            text[n++] = source.p[i] == 0 ? '$' : source.p[i];
    }
    out->p = text;
    out->n = size;
    return 1;
}

int sh_expand(sh_ctx *cx, sh_scan *scan, const sh_word *word, sh_str *out)
{
    int blank;
    return expand(cx, scan, word, out, &blank);
}

/* ---- booking --------------------------------------------------------------- */

static void book(sh_ctx *cx, sh_scan *scan, sh_path *path, int access)
{
    if (path == NULL)
        return;
    if (access == SH_READ) {
        scan->reads = 1;
        if (scan->captured)
            return;
    }
    sh_book(cx, scan->shared->targets, path, access);
}

static void add(sh_ctx *cx, sh_scan *scan, const sh_word *word, int access)
{
    sh_str text;
    if (sh_expand(cx, scan, word, &text) && text.n > 0 && !sh_null_sink(text))
        book(cx, scan, sh_resolve(cx, scan->shared->targets, text, scan->base), access);
}

static void add_all(sh_ctx *cx, sh_scan *scan, sh_words words, int access)
{
    Py_ssize_t i;
    for (i = 0; i < words.n; i++)
        add(cx, scan, words.v[i], access);
}

void sh_open_outputs(sh_ctx *cx, sh_scan *scan, sh_words writes)
{
    Py_ssize_t i;
    for (i = 0; i < writes.n; i++)
        if (sh_literal_path(writes.v[i]) || sh_looks_like_path(writes.v[i]->text, 0))
            add(cx, scan, writes.v[i], SH_WRITE);
}

static void read_inputs(sh_ctx *cx, sh_scan *scan, sh_words inputs)
{
    Py_ssize_t i;
    for (i = 0; i < inputs.n; i++)
        if (sh_looks_like_path(inputs.v[i]->text, sh_on_windows(scan->base)))
            add(cx, scan, inputs.v[i], SH_READ);
}

/* ---- inline Python scripts --------------------------------------------------- */

/* Add to found each `$NAME` and `${NAME}` that Bash expands in the script. */
static void add_references(sh_ctx *cx, sh_str script, sh_table *found)
{
    Py_ssize_t i, end;
    for (i = 0; (i = sh_chr(script, i, '$')) >= 0; i = end) {
        end = i + 1;
        if (reference(script, i, &end).n > 0 && (i == 0 || script.p[i - 1] != '\\'))
            sh_insert(cx, found, NULL, sh_cut(script, i, end));
    }
}

/* Each `$` of the path starts one of them. */
static int refers_to(sh_str path, const sh_table *found)
{
    Py_ssize_t i, end;
    for (i = 0; (i = sh_chr(path, i, '$')) >= 0; i = end)
        if (reference(path, i, &end).n == 0 || sh_lookup(found, NULL, sh_cut(path, i, end)) == NULL)
            return 0;
    return 1;
}

/* Paths of a script that Bash may have changed: only those its text gives as they are. */
static sh_words script_paths(sh_ctx *cx, const sh_word *script)
{
    sh_words paths = {NULL, 0, 0};
    sh_table found = {NULL, 0, 0};
    PyObject *written = PyTuple_GET_ITEM(sh_read_python(cx, script->text), 2);
    /* Decoding a word dropped the backslash of its escaped `$`; a heredoc keeps it. */
    const char *protected = sh_chr(script->expansion, 0, 0) >= 0 ? "$" : "\\$";
    int searched = 0;
    Py_ssize_t i;
    for (i = 0; i < PyTuple_GET_SIZE(written); i++) {
        sh_str path = sh_text(cx, PyTuple_GET_ITEM(written, i));
        if (!script->literal && sh_chr(path, 0, '$') >= 0) {
            if (!searched)
                add_references(cx, script->expansion, &found);
            searched = 1;
            if (sh_find(path, 0, protected) >= 0 || !refers_to(path, &found))
                continue;  /* Python may have made the `$`, from `\x24` */
        }
        SH_PUSH(cx, paths, sh_new_word(cx, path, script->literal));
    }
    return paths;
}

/* The paths of the script the heredoc is, read once. */
static sh_words heredoc_paths(sh_ctx *cx, sh_shared *shared, Py_ssize_t heredoc)
{
    const sh_heredoc *script = &shared->command->heredocs.v[heredoc];
    if (shared->scripts[heredoc] == NULL) {
        sh_words *paths;
        sh_swap(cx, &cx->kept);
        paths = sh_alloc(cx, 1, sizeof(sh_words));
        *paths = script_paths(cx, sh_new_word(cx, script->body, script->literal));
        shared->scripts[heredoc] = paths;
        sh_swap(cx, &cx->kept);
    }
    return *shared->scripts[heredoc];
}

/* `python3 -c SCRIPT`, or `python3 -` with a heredoc as its last stdin. */
static void run_script(sh_ctx *cx, sh_scan *scan, sh_words words, sh_words operands)
{
    Py_ssize_t i, heredoc = 0;
    if (operands.n > 1 && sh_is(operands.v[0]->text, "-c"))
        add_all(cx, scan, script_paths(cx, operands.v[1]), SH_WRITE);
    if (operands.n == 0 || !sh_is(operands.v[0]->text, "-"))
        return;
    for (i = 0; i < words.n; i++) {
        sh_str kind;
        if (words.v[i]->op && sh_fd(words.v[i]->text, &kind) <= SH_FD_IN && sh_starts(kind, "<"))
            heredoc = words.v[i]->heredoc;
    }
    if (heredoc > 0)
        add_all(cx, scan, heredoc_paths(cx, scan->shared, heredoc - 1), SH_WRITE);
}

/* Count the stdin markers on from n in text order, each given that number with give. */
static Py_ssize_t number_markers(sh_words tokens, Py_ssize_t n, int give)
{
    Py_ssize_t i, k;
    for (i = 0; i < tokens.n; i++) {
        sh_word *word = tokens.v[i];
        for (k = 0; k < word->captures.n; k++)
            n = number_markers(word->captures.v[k].tokens, n, give);
        if (!sh_heredoc_marker(tokens, i))
            continue;
        n++;
        if (give)
            word->heredoc = n;
    }
    return n;
}

/* Give each stdin marker its heredoc, unless a `<&` or `<<` of the command's own can shift the pairing. */
static void pair_heredocs(const sh_command *command, sh_words tokens)
{
    Py_ssize_t i, markers = number_markers(tokens, 0, 0), closes = 0;
    for (i = 0; (i = sh_find(command->rest, i, "<&")) >= 0; i++)
        closes++;
    if (markers != command->heredocs.n || closes != markers)
        return;
    number_markers(tokens, 0, 1);
}

/* ---- one command ------------------------------------------------------------ */

static void change_directory(sh_ctx *cx, sh_scan *scan, sh_words operands)
{
    Py_ssize_t i = 0, k;
    int ended = 0, known;
    sh_str target;
    for (; i < operands.n && !ended; i++) {
        sh_str word = operands.v[i]->text;
        for (k = 1; k < word.n && sh_any(word.p[k], "LPe"); k++)
            ;
        ended = sh_is(word, "--");
        if (!ended && !(k > 1 && k == word.n && word.p[0] == '-'))
            break;
    }
    /* A bare `cd` goes to HOME, `cd -` to OLDPWD, and one with two operands fails. */
    known = i + 1 == operands.n && !sh_is(operands.v[i]->text, "-")
            && (ended || !sh_starts(operands.v[i]->text, "-")) && sh_expand(cx, scan, operands.v[i], &target);
    scan->moves++;
    scan->base = known ? sh_resolve(cx, scan->shared->targets, target, scan->cdpath ? NULL : scan->base) : NULL;
}

/* The command is a `cd` or its like, whose operands may be hidden. */
static int run_cd(sh_ctx *cx, sh_scan *scan, sh_str name, sh_words words, int hidden)
{
    sh_words operands;
    int kind = sh_cd_operands(name, words, &operands);
    if (!kind)
        return 0;
    change_directory(cx, scan, hidden ? sh_slice(words, 0, 0) : operands);
    scan->evals += kind == SH_EVALUATES;
    return 1;
}

/* The files a cp, install or mv makes; a directory must show in the text. */
static void add_copies(sh_ctx *cx, sh_scan *scan, sh_words args, int install)
{
    sh_copy copy;
    Py_ssize_t i;
    int into;
    if (!sh_copy_parts(cx, args, install, &copy))
        return;
    into = copy.directory || copy.sources.n > 1 || sh_directory_spelling(cx, copy.target->text, scan->base);
    if (sh_literal_path(copy.target) && into && !copy.file) {
        sh_directory directory = sh_directory_of(cx, scan->shared->targets, copy.target->text, scan->base);
        for (i = 0; i < copy.sources.n; i++) {
            sh_pool mark = cx->pool;
            sh_str name;
            if (sh_literal_path(copy.sources.v[i])
                && sh_source_name(cx, copy.sources.v[i]->text, scan->base, &name))
                book(cx, scan, sh_resolve_child(cx, scan->shared->targets, &directory, name, scan->base), SH_WRITE);
            sh_release(&cx->pool, mark);
        }
    }
    else if (sh_literal_path(copy.target) && !into)
        add(cx, scan, copy.target, SH_WRITE);
    for (i = 0; i < args.n && !args.v[i]->unsure; i++)
        ;
    if (i < args.n && sh_file_sink(copy.target))
        add(cx, scan, copy.target, SH_WRITE);
}

/* The operands expanded; one that cannot be keeps its place, so that no other shifts. */
static sh_words expanded(sh_ctx *cx, sh_scan *scan, sh_words operands)
{
    sh_words out = {NULL, 0, 0};
    Py_ssize_t i;
    for (i = 0; i < operands.n; i++) {
        sh_word *word = operands.v[i];
        sh_str text;
        if (!word->literal && sh_expand(cx, scan, word, &text))
            word = sh_new_word(cx, text, 1);
        SH_PUSH(cx, out, word);
    }
    return out;
}

static void run_command(sh_ctx *cx, sh_scan *scan, sh_str name, const sh_redirects *redirects)
{
    static const char whole[] = "cat bat less more";
    static const char slice[] = "head tail sed grep egrep fgrep rg ag awk jq diff cut column";
    sh_words operands = redirects->operands, made;
    int windows = sh_on_windows(scan->base), kind;
    Py_ssize_t i;
    if (sh_writes_targets(name) || sh_in(name, "sed cp install mv mkdir mktemp gh")) {
        operands = expanded(cx, scan, operands);
        sh_open_outputs(cx, scan, redirects->writes);
        /* One operand that is unknown or splits can shift every option. */
        for (i = 0; i < operands.n; i++)
            if (operands.v[i]->unquoted && !operands.v[i]->unsure)
                return;
    }
    else
        sh_open_outputs(cx, scan, redirects->writes);
    if (run_cd(cx, scan, name, operands, 0))
        return;
    if (sh_in(name, "cp install mv")) {
        add_copies(cx, scan, operands, sh_is(name, "install"));
        return;
    }
    made = sh_created(cx, name, operands);
    if (made.n > 0) {
        add_all(cx, scan, made, SH_WRITE);
        return;
    }
    if (sh_is(name, "tee") || (sh_is(name, "sed") && sh_sed_parts(cx, operands).in_place)) {
        add_all(cx, scan, sh_operand_paths(cx, name, operands, windows), SH_WRITE);
        return;
    }
    /* `wc`, `ls` and `stat` measure a file: they put none of it into the transcript. */
    kind = sh_in(name, whole) ? SH_WHOLE : sh_in(name, slice) ? SH_SLICE : SH_NO_KIND;
    if (kind == SH_NO_KIND)
        return;
    /* A stage narrows the pipeline's output, a file of its own or not. */
    if (kind > scan->kind)
        scan->kind = kind;
    add_all(cx, scan, sh_operand_paths(cx, name, operands, windows), SH_READ);
    read_inputs(cx, scan, redirects->inputs);
}

/* ---- segments ---------------------------------------------------------------- */

/* `CDPATH=DIR` or `CDPATH+=DIR`; an empty one says nothing. */
static int sets_cdpath(sh_str text)
{
    return text.n > 7 && (sh_starts(text, "CDPATH=") || sh_starts(text, "CDPATH+="));
}

/* The words behind the leading assignments, recorded if no command follows; 0 when `export` and its kind take them. */
static int take_assignments(sh_ctx *cx, sh_scan *scan, sh_words words, sh_words *rest)
{
    Py_ssize_t i, name, end, set = 0, declared = -1;  /* where the first `export` or its kind stands */
    int refers = 0, hidden = 0;  /* hidden: no telling whether a command word follows */
    int array;  /* the last is `NAME=( … )` */
    sh_words command;
    value *values;
    for (end = 0; end < words.n; end++) {
        sh_str text = words.v[end]->text;
        Py_ssize_t equals, slash;
        if (sh_declares(text)) {
            declared = declared < 0 ? end : declared;
            refers = sh_in(text, "declare typeset local");
            continue;
        }
        if (sh_starts(text, "-")) {
            if (declared < 0)
                break;
            scan->aliased |= refers && sh_chr(text, 1, 'n') > 0;
            continue;
        }
        equals = sh_chr(text, 0, '=');
        slash = sh_chr(text, 0, '/');
        if (equals < 0 || (slash >= 0 && slash < equals))
            break;
        scan->cdpath |= sets_cdpath(text);
    }
    *rest = sh_tail(words, end);
    if (end == 0) {
        sh_redirects redirects;
        if (words.n > 0 && sh_redirecting(words.v[0]) && sh_command_first(cx, words, &command)
            && sh_declares(command.v[0]->text)) {
            sh_split_redirects(cx, command, &redirects);
            take_assignments(cx, scan, redirects.operands, &command);
        }
        return 1;
    }
    array = rest->n > 0 && sh_operator(rest->v[0], "(");
    if (declared < 0 && rest->n > 0) {
        hidden = !sh_command_first(cx, *rest, &command);
        if (!hidden && !command.v[0]->op)
            return 1;  /* one command's environment: its own words do not see it */
    }
    values = sh_alloc(cx, end, sizeof(value));
    for (i = 0; i < end; i++) {
        const sh_word *word = words.v[i];
        if ((name = sh_assigned(word->text)) > 0) {
            sh_word right = *word;
            value given = {{NULL, 0}, 0, 0, 0};
            int known;
            right.text = sh_from(word->text, name + 1);
            right.expansion = sh_from(word->expansion, name + 1);
            right.unquoted = 0;  /* a value is not split */
            sh_swap(cx, &cx->scope);
            /* One before an `export` lasts only if that names it. */
            known = !hidden && i > declared && word->text.p[name] == '=' && !(array && i + 1 == end)
                    && expand(cx, scan, &right, &given.text, &given.blank);
            sh_swap(cx, &cx->scope);
            if (known && given.blank < 0)
                given = literal_value(cx, given.text);
            given.evals = known ? 0 : -1;
            values[i] = given;
        }
        /* `export` and its kind set no name before every word is expanded. */
        for (; set <= i && (declared < 0 || i + 1 == end); set++)
            if ((name = sh_assigned(words.v[set]->text)) > 0)
                assign(cx, scan, sh_cut(words.v[set]->text, 0, name), values[set].evals < 0 ? NULL : &values[set]);
    }
    if (rest->n == 0 || (declared < 0 && !array))
        return 1;
    for (i = array ? sh_matching_paren(*rest, 0) + 1 : 0; i < rest->n; i++)
        if ((name = sh_assigned(rest->v[i]->text)) > 0)
            sh_forget(cx, scan, sh_cut(rest->v[i]->text, 0, name));
    return declared < 0;
}

/* The words with the braces of all but the leading assignments expanded. */
static sh_words expand_braces(sh_ctx *cx, sh_words words)
{
    Py_ssize_t from = 0;
    while (from < words.n && sh_assigned(words.v[from]->text))
        from++;
    return sh_expand_braces(cx, words, from);
}

static void enter(sh_scan *nested, const sh_scan *scan)
{
    memset(nested, 0, sizeof(*nested));
    nested->shared = scan->shared;
    nested->outer = scan;
    nested->base = scan->base;
    nested->depth = scan->depth + 1;
    nested->repeats = scan->repeats;
    nested->captured = scan->captured;
    nested->aliased = scan->aliased;
    nested->cdpath = scan->cdpath;
}

static void run_tokens(sh_ctx *cx, sh_scan *scan, sh_words tokens)
{
    sh_segments segments;
    sh_list list;
    Py_ssize_t i;
    if (scan->shared->walks) {
        sh_walk(cx, scan, tokens);
        return;
    }
    segments = sh_split_segments(cx, tokens);
    sh_list_open(scan, &list);
    for (i = 0; i < segments.n; i++) {
        if (segments.v[i].op != SH_FIRST)
            sh_list_step(cx, scan, &list, segments.v[i].op);
        sh_scan_segment(cx, scan, segments.v[i].words);
    }
}

/* Run the tokens in a scan nested in this one, whose output is the command's own; whether it read. */
static int run_nested(sh_ctx *cx, sh_scan *scan, sh_words tokens, int names)
{
    sh_pool mark = cx->scope;
    sh_scan nested;
    enter(&nested, scan);
    if (!names) {
        nested.outer = NULL;
        nested.aliased = 0;
    }
    run_tokens(cx, &nested, tokens);
    if (nested.reads) {
        scan->reads = 1;
        if (nested.kind > scan->kind)
            scan->kind = nested.kind;
    }
    sh_release(&cx->scope, mark);
    return nested.reads;
}

/* The commands of a `bash -c` string: which names the child sees is not tracked. */
void sh_scan_child(sh_ctx *cx, sh_scan *scan, sh_words tokens)
{
    run_nested(cx, scan, tokens, 0);
}

/* The writes of a `$( … )`; what it reads goes to its captor. */
static void run_captured(sh_ctx *cx, sh_scan *scan, sh_words prefix, sh_words tokens)
{
    sh_pool mark = cx->scope;
    sh_scan nested;
    sh_words rest;
    Py_ssize_t i;
    if (scan->depth >= SH_MAX_DEPTH)
        return;
    prefix = expand_braces(cx, prefix);
    enter(&nested, scan);
    nested.captured = 1;
    for (i = 0; i < prefix.n && !sh_declares(prefix.v[i]->text); i++)
        ;
    if (i == prefix.n)  /* `export` and its kind set no name before every word is expanded */
        take_assignments(cx, &nested, prefix, &rest);
    run_tokens(cx, &nested, tokens);
    sh_release(&cx->scope, mark);
    take_assignments(cx, scan, prefix, &rest);
}

/* A `)` of the expression closes none of its own: Bash runs the `(( … ))` as nested subshells. */
static int unbalanced(sh_words words)
{
    Py_ssize_t i, depth = 0;
    for (i = 0; i < words.n && depth >= 0; i++)
        depth += sh_operator(words.v[i], "(") - sh_operator(words.v[i], ")");
    return depth < 0;
}

/* A `( … )`: its commands join this scan's, but its `cd` and names stay inside. */
static void run_subshell(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    Py_ssize_t close = scan->depth < SH_MAX_DEPTH ? sh_matching_paren(words, 0) : -1;
    sh_redirects after;
    int read;
    if (close < 0 || !sh_split_redirects(cx, sh_tail(words, close + 1), &after) || after.operands.n > 0)
        return;
    if (words.v[0]->doubled && words.v[close]->doubled && !unbalanced(sh_slice(words, 2, close - 1))) {
        /* An arithmetic command: its `>` compares, but the redirect behind it still opens. */
        forget_all(cx, scan, sh_expression_names(cx, sh_slice(words, 2, close - 1)));
        sh_open_outputs(cx, scan, after.writes);
        return;
    }
    read = run_nested(cx, scan, sh_slice(words, 1, close), 1);
    sh_open_outputs(cx, scan, after.writes);
    if (read)
        read_inputs(cx, scan, after.inputs);
}

/* The commands of a `$( … )`, and the index of the word that holds it. */
typedef struct {
    sh_words tokens;
    Py_ssize_t at;
} substitution;

typedef struct {
    substitution *v;
    Py_ssize_t n, cap;
} substitutions;

/* The text ends in the default of a `${NAME:-` or its like that bash does not run, as the name has a value. */
static int skips_default(const sh_scan *scan, sh_str text)
{
    const value *held;
    Py_ssize_t start, i;
    int colon;
    for (start = text.n - 1; start > 0 && !(text.p[start] == '{' && text.p[start - 1] == '$'); start--)
        if (text.p[start] == '}')
            return 0;
    for (i = ++start; i < text.n && sh_name_char(text.p[i]); i++)
        ;
    held = value_of(scan, sh_cut(text, start, i));
    colon = i < text.n && text.p[i] == ':';
    i += colon;
    return held != NULL && i < text.n && sh_any(text.p[i], "-=?") && (!colon || held->text.n > 0);
}

/* A command's leading assignments, made in a scan of their own as far as a word that sees them asks. */
typedef struct {
    sh_scan scan;
    Py_ssize_t taken, leading;  /* the words made, and those seen to stand before any command word */
} assignments;

/* The scan whose names the word at `at` sees: in a leading assignment, those set before it too. */
static sh_scan *names_at(sh_ctx *cx, sh_scan *scan, assignments *made, sh_words words, Py_ssize_t at)
{
    sh_words rest;
    Py_ssize_t name, close;
    if (made->scan.shared == NULL) {
        enter(&made->scan, scan);
        made->scan.depth = scan->depth;
    }
    while (made->leading <= at && (name = sh_assigned(words.v[made->leading]->text)) > 0) {
        Py_ssize_t array = made->leading++;
        if (made->leading < words.n && sh_operator(words.v[made->leading], "(")) {
            take_assignments(cx, &made->scan, sh_slice(words, made->taken, array), &rest);
            sh_forget(cx, &made->scan, sh_cut(words.v[array]->text, 0, name));
            close = sh_matching_paren(words, made->leading);
            made->taken = made->leading = close < 0 ? words.n : close + 1;
        }
    }
    if (made->leading <= at)
        return scan;
    if (made->taken < at) {
        take_assignments(cx, &made->scan, sh_slice(words, made->taken, at), &rest);
        made->taken = at;
    }
    return &made->scan;
}

/* The heredocs of a `$( … )` that does not run, or not in this pass of an unrolled loop. */
static void skip_heredocs(const sh_scan *scan, sh_words tokens)
{
    Py_ssize_t i, k;
    for (i = 0; i < tokens.n; i++) {
        for (k = 0; k < tokens.v[i]->captures.n; k++)
            skip_heredocs(scan, tokens.v[i]->captures.v[k].tokens);
        if (tokens.v[i]->heredoc > 0) {
            Py_ssize_t *repeats = &scan->shared->command->heredocs.v[tokens.v[i]->heredoc - 1].repeats;
            *repeats = scan->repeats > 1 && *repeats > 0 ? *repeats - 1 : 0;
        }
    }
}

/* The words with each unquoted `$( … )` cut to its `$`, which a word glued to the close joins; 0 at an unclosed one. */
static int take_substitutions(sh_ctx *cx, sh_scan *scan, sh_words words, sh_words *outer, substitutions *inner)
{
    Py_ssize_t i, k, close;
    substitution found;
    assignments made;
    Py_ssize_t open = scan->skipped, before;  /* the `${` the words up to this one leave open, and those before it */
    int glued = 0, skipped = open > 0, behind;  /* what is open does not run, now and before this word */
    memset(&made, 0, sizeof(made));
    outer->v = NULL;
    outer->n = outer->cap = 0;
    for (i = 0; i < words.n; i++) {
        sh_word *word = words.v[i];
        if (!glued)
            SH_PUSH(cx, *outer, word);
        found.at = outer->n - 1;
        before = glued || skipped ? open : 0;
        behind = skipped;
        open = word->opened + (before > word->closed ? before - word->closed : 0);
        skipped = open > 0 && (skipped || (word->opened == 1 && open == 1
                                           && skips_default(names_at(cx, scan, &made, *outer, found.at), word->expansion)));
        glued = 0;
        for (k = 0; k < word->captures.n; k++)
            if (word->captures.v[k].closed >= before) {
                found.tokens = word->captures.v[k].tokens;
                SH_PUSH(cx, *inner, found);
            }
            else if (behind)
                skip_heredocs(scan, word->captures.v[k].tokens);
        if (!word->op && word->expansion.n > 0 && word->expansion.p[word->expansion.n - 1] == '$'
            && i + 1 < words.n && sh_operator(words.v[i + 1], "(") && !words.v[i + 1]->doubled) {
            if ((close = sh_matching_paren(words, i + 1)) < 0)
                return 0;
            found.tokens = sh_slice(words, i + 2, close);
            if (open == 0)
                SH_PUSH(cx, *inner, found);
            else if (skipped)
                skip_heredocs(scan, found.tokens);
            glued = words.v[close]->glued;
            i = close;
        }
    }
    scan->skipped = skipped ? open : 0;
    return 1;
}

/* Run each `$( … )` of the words that Bash runs, and leave its `$`; 0 at an unclosed one. */
static int run_substitutions(sh_ctx *cx, sh_scan *scan, sh_words *words)
{
    const sh_words none = {NULL, 0, 0};
    sh_pool mark = cx->scope;
    sh_words outer;
    substitutions inner = {NULL, 0, 0};
    assignments made;
    Py_ssize_t i;
    int closed = take_substitutions(cx, scan, *words, &outer, &inner);
    memset(&made, 0, sizeof(made));
    for (i = 0; closed && i < inner.n; i++)
        run_captured(cx, names_at(cx, scan, &made, outer, inner.v[i].at), none, inner.v[i].tokens);
    sh_release(&cx->scope, mark);
    *words = outer;
    return closed;
}

/* A command behind leading redirects books nothing, but it may move or set names; one out of sight does both. */
static void run_redirected(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    sh_redirects redirects;
    sh_words command;
    sh_str name;
    if (!sh_command_first(cx, words, &command)) {
        change_directory(cx, scan, sh_slice(words, 0, 0));
        scan->evals++;
        return;
    }
    name = sh_basename(command.v[0]->text);
    sh_split_redirects(cx, sh_tail(command, 1), &redirects);
    forget_set(cx, scan, name, redirects.operands);
    run_cd(cx, scan, name, redirects.operands, 1);
}

static void run_segment(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    sh_words inner, segment, operands;
    sh_redirects redirects;
    Py_ssize_t at;
    sh_str name;
    int walks = scan->shared->walks;
    if (scan->skipped > 0) {
        run_substitutions(cx, scan, &words);  /* the rest is text of a default Bash does not run */
        return;
    }
    sh_forget_arithmetic(cx, scan, words);
    if (words.n > 0 && sh_operator(words.v[0], "(")) {
        run_subshell(cx, scan, words);
        return;
    }
    if ((at = sh_capture(words, &inner)) >= 0) {
        run_captured(cx, scan, sh_slice(words, 0, at), inner);
        take_assignments(cx, scan, sh_slice(words, at, at + 1), &segment);  /* the name holds runtime output */
        return;
    }
    if (walks && !run_substitutions(cx, scan, &words))
        return;
    if (!take_assignments(cx, scan, expand_braces(cx, words), &segment))
        return;
    if (walks && segment.n > 0) {
        if (scan->shared->functions.n > 0)
            segment = sh_called(cx, scan, segment);
        segment = sh_unwrapped(cx, scan, segment);
    }
    if (segment.n == 0)
        return;
    name = sh_basename(segment.v[0]->text);
    operands = sh_tail(segment, 1);
    forget_set(cx, scan, name, operands);
    if (!sh_split_redirects(cx, operands, &redirects))
        run_cd(cx, scan, name, operands, 1);  /* refused, it still runs */
    else {
        if (sh_python_name(name))
            run_script(cx, scan, operands, redirects.operands);
        redirects.operands = sh_clone_operands(name, redirects.operands);
        run_command(cx, scan, name, &redirects);
    }
    if (sh_redirecting(segment.v[0]))
        run_redirected(cx, scan, segment);
}

/* One command, `( … )` or capture. */
void sh_scan_segment(sh_ctx *cx, sh_scan *scan, sh_words words)
{
    sh_pool mark = cx->pool;
    run_segment(cx, scan, words);
    sh_release(&cx->pool, mark);
}

/* Add what a command run in cwd reads and writes to targets; a heredoc in a default Bash skips loses repeats. */
void sh_scan_targets(sh_ctx *cx, const sh_command *command, sh_str cwd, sh_targets *targets)
{
    sh_words tokens = command->tokens;
    sh_shared shared;
    sh_scan scan;
    /* Braces are kept only where they alone made the text unreadable, and then it books writes only. */
    if (tokens.n == 0 && sh_chr(command->rest, 0, '{') >= 0)
        tokens = sh_tokens(cx, command->rest, 1);
    memset(&shared, 0, sizeof(shared));
    memset(&scan, 0, sizeof(scan));
    shared.targets = targets;
    shared.command = command;
    shared.lastpipe = -1;
    if (command->heredocs.n > 0) {
        shared.scripts = sh_alloc(cx, command->heredocs.n, sizeof(sh_words *));
        memset(shared.scripts, 0, (size_t)command->heredocs.n * sizeof(sh_words *));
        pair_heredocs(command, tokens);
    }
    if (sh_needs_walk(command->rest) && sh_confirms_walk(tokens)) {
        shared.walks = 1;
        shared.arithmetic = sh_find(command->rest, 0, "$((") >= 0;
        shared.walk_budget = command->rest.n + WALK_FLOOR;
        sh_function_names(cx, tokens, &shared.functions);
    }
    scan.shared = &shared;
    scan.base = sh_spelled(cx, targets, cwd);
    scan.repeats = 1;
    scan.captured = command->tokens.n == 0;
    run_tokens(cx, &scan, tokens);
    if (scan.reads && !scan.captured && scan.kind > targets->kind)
        targets->kind = scan.kind;
}
