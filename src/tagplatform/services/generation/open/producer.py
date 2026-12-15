from .pipeline import generate_async
from ..base import register_producer
from . import OPEN_PIPELINE_VERSION, run_open_generation


class OpenTagProducer:
    mode = "open"
    builds_prompt = True
    prompt_version = OPEN_PIPELINE_VERSION

    async def produce_async(self, spec, llm, embedder, **options):
        return await generate_async(spec, llm, embedder, **options)

    def produce(self, spec, llm, embedder, trace=None, **options):
        return run_open_generation(spec, llm, embedder, **options)


register_producer(OpenTagProducer())
