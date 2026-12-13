# One capture per tick. Only an opaque reference is passed to consumers.
@Reflex(Stream)
    spider_cam.frame spider_cam.capture;
    1 $shot=frame_ref;

    @Action
        preview.frame_ref;
        $(shot);
    @
@
