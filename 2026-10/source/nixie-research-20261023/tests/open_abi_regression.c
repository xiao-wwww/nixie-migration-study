#define _GNU_SOURCE
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

static int failures;

static void check(int condition, const char *name) {
    printf("%s %s\n", condition ? "PASS" : "FAIL", name);
    failures += !condition;
}

int main(void) {
    Dl_info provider;
    if (dladdr((void *)open, &provider) != 0)
        printf("open_provider=%s\n", provider.dli_fname);

    char directory[] = "/tmp/nixie-open-abi-XXXXXX";
    if (mkdtemp(directory) == NULL) {
        perror("mkdtemp");
        return 2;
    }
    char path[512];
    snprintf(path, sizeof(path), "%s/created", directory);
    mode_t saved_umask = umask(0);

    int fd = open("/dev/null", O_RDONLY);
    check(fd >= 0, "open two arguments O_RDONLY");
    if (fd >= 0) close(fd);

    fd = open(directory, O_RDONLY | O_DIRECTORY);
    check(fd >= 0, "open two arguments O_DIRECTORY");
    if (fd >= 0) close(fd);

    fd = open(path, O_CREAT | O_EXCL | O_RDWR, 0640);
    check(fd >= 0, "open three arguments O_CREAT");
    if (fd >= 0) {
        struct stat status;
        check(fstat(fd, &status) == 0 && (status.st_mode & 0777) == 0640,
              "O_CREAT preserves mode 0640");
        const char payload[] = "nixie-abi\n";
        check(write(fd, payload, sizeof(payload)) == sizeof(payload),
              "created descriptor accepts writes");
        close(fd);
    }

    fd = open(path, O_RDONLY);
    check(fd >= 0, "open created file with two arguments");
    if (fd >= 0) {
        char actual[32] = {0};
        ssize_t count = read(fd, actual, sizeof(actual));
        check(count == 11 && memcmp(actual, "nixie-abi\n", 11) == 0,
              "reopened payload matches");
        close(fd);
    }

    fd = open(directory, O_TMPFILE | O_RDWR, 0604);
    if (fd >= 0) {
        struct stat status;
        check(fstat(fd, &status) == 0 && (status.st_mode & 0777) == 0604,
              "O_TMPFILE preserves mode 0604");
        close(fd);
    } else if (errno == EOPNOTSUPP || errno == EISDIR || errno == ENOENT) {
        printf("SKIP O_TMPFILE filesystem does not support it errno=%d\n", errno);
    } else {
        perror("open O_TMPFILE");
        check(0, "open O_TMPFILE unexpected failure");
    }

    unlink(path);
    errno = 0;
    fd = open(path, O_RDONLY);
    check(fd == -1 && errno == ENOENT, "missing two argument open preserves ENOENT");
    if (fd >= 0) close(fd);
    umask(saved_umask);
    rmdir(directory);
    printf("failures=%d\n", failures);
    return failures ? 1 : 0;
}
