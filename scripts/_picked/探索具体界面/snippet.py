CaptureStep(
    name="探索具体界面",
    save_full_as="探索具体界面.png",
    crops=(
        CropSpec("03.png", Region(x1=987, y1=800, x2=1050, y2=859)),
        CropSpec("04.png", Region(x1=888, y1=813, x2=943, y2=859)),
    ),
    next_tap=None,
    wait_after=2.0,
)
