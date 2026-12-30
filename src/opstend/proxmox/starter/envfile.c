#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
/* opstend-envfile DIR -- PROGRAM ARGS...: every file of DIR becomes an environment
   variable (its name, its content without one trailing newline), then PROGRAM runs.
   opstend-envfile DIR --args: the same, with PROGRAM ARGS... from the file DIR/.args,
   each word ended by a zero byte. For words that LXC would take apart on its line. */
static char **words_of(const char *dir) {
    char path[4096];
    snprintf(path, sizeof path, "%s/.args", dir);
    FILE *f = fopen(path, "r");
    if (!f) return NULL;
    size_t size = 0, room = 65536, count = 0, n;
    char *all = malloc(room);
    while (all && (n = fread(all + size, 1, room - size, f)) > 0) {
        size += n;
        if (size == room) all = realloc(all, room *= 2);
    }
    int bad = ferror(f);
    fclose(f);
    if (!all || bad || size == 0 || all[size - 1] != 0) return NULL;
    for (size_t i = 0; i < size; i++) count += all[i] == 0;
    char **words = calloc(count + 1, sizeof *words);
    if (!words) return NULL;
    char *next = all;
    for (size_t i = 0; i < count; i++, next += strlen(next) + 1) words[i] = next;
    return words;
}
int main(int argc, char **argv) {
    char **program;
    if (argc >= 4 && strcmp(argv[2], "--") == 0) program = argv + 3;
    else if (argc != 3 || strcmp(argv[2], "--args") != 0) return 64;
    else if (!(program = words_of(argv[1]))) return 67;
    DIR *d = opendir(argv[1]);
    if (!d) return 65;
    struct dirent *e;
    while ((e = readdir(d)) != NULL) {
        if (e->d_name[0] == '.') continue;
        char path[4096];
        snprintf(path, sizeof path, "%s/%s", argv[1], e->d_name);
        FILE *f = fopen(path, "r");
        if (!f) return 66;
        static char buf[65536];
        size_t n = fread(buf, 1, sizeof buf - 1, f);
        fclose(f);
        if (n && buf[n - 1] == '\n') n--;
        buf[n] = 0;
        setenv(e->d_name, buf, 1);
    }
    closedir(d);
    execvp(program[0], program);
    return 127;
}
