"""Construct the exact frozen-image preprocessor in the GPU worker process."""


def PixelPrep(judge):
    from ._pixels_cuda import PixelPrep as Processor

    return Processor(judge)
