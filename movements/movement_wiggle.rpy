label movement_wiggle:
    # playful rotation and wiggle
    show target:
        parallel:
            ease 0.2 rotate -3
            ease 0.2 rotate 3
            repeat
        parallel:
            ease 0.15 xoffset -4
            ease 0.15 xoffset 4
            repeat
