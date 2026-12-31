"""Read the Consumer Key with the Runtime role before VeADK loads config."""

import os
import sys
import json

try:
    from runtime_model_key import ModelKeyUnavailable, configure_model_key
except ModuleNotFoundError:
    from engine.runtime_model_key import ModelKeyUnavailable, configure_model_key


def main() -> None:
    try:
        if "MODEL_AGENT_API_KEY" in os.environ:
            raise ModelKeyUnavailable(
                "MODEL_KEY_DIRECT_INPUT_UNSUPPORTED", stage="references"
            )
        receipt = configure_model_key()
    except ModelKeyUnavailable as exc:
        print(json.dumps(exc.receipt()), file=sys.stderr, flush=True)
        sys.exit("S02 model credential unavailable (" + exc.code + ")")
    print(json.dumps(dict(receipt, event="model-key-ready")), flush=True)
    os.execv(sys.executable, [sys.executable, "-m", "managed_app"])


if __name__ == "__main__":
    main()
