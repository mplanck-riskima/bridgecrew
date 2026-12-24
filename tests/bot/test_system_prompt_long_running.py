from core import system_prompt as sp


def test_long_running_guidance_in_both_prompts():
    for prompt in (sp.STATIC_SYSTEM_PROMPT, sp.STATIC_SYSTEM_PROMPT_SCHEDULED):
        assert "Long-running processes" in prompt
        assert "DETACHED_PROCESS" in prompt
        assert "setsid nohup" in prompt
