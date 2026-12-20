#include <dirent.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
/* opstend-envfile DIR -- PROGRAM ARGS...: every file of DIR becomes an environment
   variable (its name, its content without one trailing newline), then PROGRAM runs. */
int main(int argc, char **argv) {
    int i = 1;
    if (argc < 4 || strcmp(argv[2], "--") != 0) return 64;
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
    i = 3;
    execvp(argv[i], argv + i);
    return 127;
}
