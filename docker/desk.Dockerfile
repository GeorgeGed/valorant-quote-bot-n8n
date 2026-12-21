# The Quote Desk build job (Cloud Run job quote-desk-build, board/cloud_desk.py, 21 Dec 2026).
# The quote-core image the nightly runs, by digest and unchanged, plus board/: no package is added,
# nothing it runs moves. cloudbuild-desk.yaml builds it as quote-desk; quote-core:latest is not touched.
ARG BASE=europe-west2-docker.pkg.dev/valbot-desk/valbot/quote-core@sha256:b4d0735ea93299914b3ac668f39d2b08349cd481ad84b15b2464d373e4d6ed52
FROM ${BASE}
COPY board /app/board
RUN find /app/board -name __pycache__ -prune -exec rm -rf {} + \
    && python -c "import ast, pathlib; [ast.parse(p.read_text()) for p in pathlib.Path('/app/board').glob('*.py')]"
CMD ["python", "board/cloud_desk.py"]
