# The rehearsal image (docs/rehearsal.md): the board image, plus the stand-in agent and the stand-in forge.
# tests/e2e/run.sh builds the board image as "gemba-board-rehearsal-base" first.
FROM gemba-board-rehearsal-base
USER root
COPY tests/e2e/demo /usr/local/bin/demo
COPY tests/e2e/demo.sh tests/e2e/local.sh tests/e2e/rehearse.py /rehearsal/
# The session script takes its harnesses and its forge only from its own folders. Python must not start in /src:
# there it finds the source of the board and not the installed board.
RUN host=$(cd / && python -c 'import gemba.agents, os; print(os.path.dirname(gemba.agents.__file__))')/agent_host \
 && cp /rehearsal/demo.sh "$host/harnesses/" \
 && cp /rehearsal/local.sh "$host/forges/" \
 && chmod 755 /usr/local/bin/demo
USER gemba
ENV GEMBA_FORGE=local
CMD ["python", "/rehearsal/rehearse.py"]
