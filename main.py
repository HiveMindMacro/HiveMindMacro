import sys

if __name__ == "__main__":
    if "--watch" in sys.argv:  # beside a running Hive Mind, in case it crashes (nothing else of it is loaded)
        from hivemind.recover import watch
        watch(sys.argv[sys.argv.index("--watch") + 1])
    else:
        from hivemind.app import main
        main()
