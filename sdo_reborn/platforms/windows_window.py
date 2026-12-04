"""Fit the initial Windows window to its monitor's usable desktop."""


def center_in_work_area(window):
    from System.Drawing import Size
    from System.Windows.Forms import FormStartPosition, Screen

    form = window.native
    area = Screen.FromControl(form).WorkingArea
    width = min(form.Width, area.Width)
    height = min(form.Height, area.Height)
    form.StartPosition = FormStartPosition.Manual
    form.MaximizedBounds = area
    form.MinimumSize = Size(min(form.MinimumSize.Width, width), min(form.MinimumSize.Height, height))
    form.SetBounds(
        area.X + (area.Width - width) // 2,
        area.Y + (area.Height - height) // 2,
        width,
        height,
    )
