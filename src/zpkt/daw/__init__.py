"""zpkt.daw: a DAW of our own, without a window. It owns the project, the plug-ins and the render, and asks Live
only for what only Live can do. Read README.md in this folder first.

    project = importer.from_als("song.als", folder)       # the project, from a Live set
    plan.coverage(project)                                 # what is ours, what is still Live's
    Render(project, 0, 32, live=livepatch.Door()).run()    # render; Live's stages go out to Live in waves
    validate.plugins(...) / validate.tracks(...)           # our sound against Live's; the trust file follows
"""
