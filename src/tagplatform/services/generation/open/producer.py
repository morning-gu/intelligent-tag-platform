from ..base import register_producer
from . import OPEN_PIPELINE_VERSION, run_open_generation


class OpenTagProducer:
    mode = "open"
    builds_prompt = True
    prompt_version = OPEN_PIPELINE_VERSION

    def produce(self, spec, llm, embedder, trace=None, **options):
        return run_open_generation(spec, llm, embedder, **options)


register_producer(OpenTagProducer())
