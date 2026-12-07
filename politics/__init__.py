"""Politics quote lane. Separate from the VALORANT desk on purpose.

Nothing in worker/ imports this package and docker/core.Dockerfile does not copy
it, so a change here cannot reach the deployed VALORANT job. It reuses
worker/matching.py for the verbatim gate and runs dark: nothing here posts.
"""
