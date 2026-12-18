"""Common PDF formatting for local flat and outside dimensions."""


def folded_length_text(value):
    return "—" if value is None else f"{value:.2f}"
