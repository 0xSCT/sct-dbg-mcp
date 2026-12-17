#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

int twice(int number) {
    return number * 2;
}

int main(int argc, char **argv) {
    setbuf(stdout, NULL);
    printf("pid=%ld\n", (long)getpid());
    for (int i = 1; i < argc; ++i)
        printf("arg=[%s]\n", argv[i]);
    if (argc > 1 && !strcmp(argv[1], "wait"))
        pause();
    if (argc > 1 && !strcmp(argv[1], "late")) {
        sleep(2);
        puts("finished waiting");
    }
    if (argc > 1 && !strcmp(argv[1], "crash"))
        raise(SIGSEGV);
    if (argc > 1 && !strcmp(argv[1], "stream")) {
        alarm(10);
        for (;;)
            puts("a continuous stream of output");
    }
    if (argc > 1 && !strcmp(argv[1], "large"))
        for (int i = 0; i < 5000; ++i)
            puts("a full line of program output");
    printf("answer=%d\n", twice(21));
    return 0;
}
