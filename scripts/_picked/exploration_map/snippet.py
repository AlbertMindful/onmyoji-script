CaptureStep(
    name="exploration_map",
    save_full_as="exploration_map.png",
    crops=(
        CropSpec("05.png", Region(x1=513, y1=26, x2=555, y2=87)),
    ),
    next_tap=None,
    wait_after=2.0,
)
