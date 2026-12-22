FROM scratch AS manual
COPY docs/ /manual/

FROM scratch AS website
COPY web/ /site/

FROM scratch AS release
COPY --from=website /site/ /srv/
