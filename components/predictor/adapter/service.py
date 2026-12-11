"""Arranque del servicio Predictor: `python -m components.predictor.adapter.service`."""
import logging

from shared.data_access import create_store
from shared.runtime import Runtime, serve

from components.predictor.adapter.component import component


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    serve(Runtime(component, create_store()))


if __name__ == "__main__":
    main()
