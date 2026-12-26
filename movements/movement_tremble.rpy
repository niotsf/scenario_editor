label movement_tremble:
    # quick, uneven tremble
    show target:
        parallel:
            linear 0.06 xoffset -3
            linear 0.06 yoffset 2
        parallel:
            linear 0.06 xoffset 3
            linear 0.06 yoffset -2
        repeat
