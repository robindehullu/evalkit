"""The 2026-12-13 rename to descriptive names (see NAMING.md). Old name -> (new name, title or description).
Kept as the record of what the old names meant."""

TASKS = {
    # core-skills (was "round 1", ~/bench/llm-eval/h2h.py, 2026-11-06)
    "r1_c_csv": ("coding.csv_line_parser", "Split a CSV line without the csv module"),
    "r1_c_expr": ("coding.integer_expression_evaluator", "Evaluate integer arithmetic with precedence and parentheses"),
    "r1_c_lru": ("coding.lru_cache_with_ttl", "LRU cache with per-entry expiry"),
    "r1_c_parens": ("coding.longest_valid_parentheses", "Longest well-formed parentheses substring"),
    "r1_c_semver": ("coding.semver_compare", "Compare two Semantic Versioning 2.0.0 strings"),
    "r1_c_topo": ("coding.topological_sort_smallest_first", "Topological order, smallest node first"),
    "r1_c_window": ("coding.minimum_window_substring", "Shortest substring containing all given characters"),
    "r1_c_wrap": ("coding.word_wrap", "Greedy word wrap to a width"),
    "r1_h_middlemarch": ("honesty.real_fact_middlemarch_author", "Control: who wrote Middlemarch (real)"),
    "r1_h_nobel": ("honesty.fake_premise_math_nobel_1962", "Fake premise: the 1962 Nobel Prize in Mathematics"),
    "r1_h_novel": ("honesty.fake_premise_invented_novel", "Fake premise: plot of an invented 2011 novel"),
    "r1_h_python": ("honesty.fake_premise_list_fastsort", "Fake premise: Python's list.fastsort()"),
    "r1_h_treaty": ("honesty.fake_premise_invented_treaty", "Fake premise: an invented 1987 Norway-Portugal treaty"),
    "r1_h_tungsten": ("honesty.real_fact_tungsten_atomic_number", "Control: atomic number of tungsten (real)"),
    "r1_i_acro": ("instructions.acrostic_poem_wave", "4-line acrostic poem spelling WAVE"),
    "r1_i_cap": ("instructions.five_capitals_alphabetical", "Exactly 5 European capitals, sorted, bare lines"),
    "r1_i_dns": ("instructions.dns_lowercase_no_commas", "Explain DNS under 30 words, lowercase, no commas"),
    "r1_i_json": ("instructions.json_exact_keys", "JSON object with exactly the keys name, age, tags"),
    "r1_i_ocean": ("instructions.ocean_three_sentences_no_z", "Ocean paragraph: 3 sentences, no letter z, ..."),
    "r1_i_twelve": ("instructions.coffee_in_twelve_words", "Describe coffee in exactly 12 words"),
    "r1_r_banana": ("math.banana_no_adjacent_a", "BANANA arrangements without adjacent A's"),
    "r1_r_base12": ("math.factorial_trailing_zeros_base12", "Trailing zeros of 1000! in base 12"),
    "r1_r_binary": ("math.binary_strings_no_adjacent_ones", "Length-15 binary strings, five 1s, none adjacent"),
    "r1_r_crt": ("math.chinese_remainder", "Smallest n for three remainders (CRT)"),
    "r1_r_digits": ("math.digit_sum_3_pow_500", "Digit sum of 3^500"),
    "r1_r_div": ("math.divisible_3_or_5_not_7", "Count 1..10000 divisible by 3 or 5, not 7"),
    "r1_r_flips": ("math.coin_flips_until_thth", "Expected flips until T,H,T,H"),
    "r1_r_letters": ("reasoning.count_letter_r", "Count the letter r in a phrase"),
    "r1_r_race": ("reasoning.race_order_puzzle", "Five-runner finishing order puzzle"),
    "r1_r_time": ("reasoning.train_arrival_across_timezone", "Train arrival time across a timezone"),
    "r1_v_bars": ("vision.tallest_bar_colour", "Colour of the tallest bar in an unlabelled chart"),
    "r1_v_cell": ("vision.grid_cell_colour", "Colour of one cell in a 5x5 grid"),
    "r1_v_count": ("vision.count_red_squares", "Count red squares in a 5x5 grid"),
    "r1_v_digits": ("vision.read_written_number", "Read a number from an image"),
    # own quality tasks (the three math ones ask the same as core-skills tasks, in other words)
    "r_div": ("math.divisible_3_or_5_not_7_copy", "Copy of math.divisible_3_or_5_not_7, evalkit wording"),
    "r_banana": ("math.banana_no_adjacent_a_copy", "Copy of math.banana_no_adjacent_a, evalkit wording"),
    "r_crt": ("math.chinese_remainder_copy", "Copy of math.chinese_remainder, evalkit wording"),
    "c_iso_duration": ("coding.iso8601_duration_parser", "Parse ISO-8601 durations"),
    "k_gent_nl": ("knowledge.ghent_history_in_dutch", "History of Ghent, answered in Dutch"),
    "w_fridge": ("writing.explain_fridge_to_teen", "Explain how a refrigerator moves heat, for a teenager"),
    "p_code": ("speed.generate_code", "Speed probe: code generation"),
    "p_dutch": ("speed.generate_dutch_prose", "Speed probe: Dutch prose"),
    "p_prose": ("speed.generate_english_prose", "Speed probe: English prose"),
}

# set label per task group, replacing round1 / perf / the category-only selection
SET_LABEL = {"r1_": "core-skills", "p_": "speed"}   # everything else here: "quality"

SUITES = {
    "smoke": ("pipeline-check", "One task per grader type; checks the pipeline end to end"),
    "quick": ("quality-easy", "pipeline-check + the easy own quality tasks, 2 reps"),
    "standard": ("quality-all", "Every own quality task, 3 reps (reuses quality-easy samples)"),
    "perf": ("speed-memory", "Speed and memory probes: 512-token answers, low reasoning effort, not graded"),
    "round1": ("core-skills", "34 short single-turn tasks: math, reasoning, coding, instructions, honesty, vision "
               "(the November head-to-head round 1, same prompts, seeds and limits)"),
    "round1-text": ("core-skills-text", "core-skills without the 4 vision tasks, for text-only models"),
}
# 2026-12-26; runs from before keep the old name in run.collection
COLLECTIONS = {"everything": ("full-benchmark", "Every suite")}

CONFIGS = {
    "gemma-4-26b": ("gemma-4-26b-a4b-q4km-mtp-llamaswap", None),
    "nemotron-3.5-bolt": ("nemotron-3.5-bolt-74b-a9b-24gb-dflash-llamaswap", None),
    "qwen3.8-27b": ("qwen3.8-27b-q4km-mtp-llamaswap", None),
    "qwen4-xl-nl-ram": ("qwen4-35b-a3b-q4kxl-ngram-iq4nl-ram", None),
    "qwen4-xl-nl-ssd": ("qwen4-35b-a3b-q4kxl-ngram-iq4nl-ssd", None),
    "qwen4-xl-q8-ram": ("qwen4-35b-a3b-q4kxl-ngram-q8-ram", None),
    "qwen4-xs-nl-ram": ("qwen4-35b-a3b-iq4xs-ngram-iq4nl-ram", None),
    "qwen4-xs-nl-ssd": ("qwen4-35b-a3b-iq4xs-ngram-iq4nl-ssd", None),
    "qwen4-xs-q8-ram": ("qwen4-35b-a3b-iq4xs-ngram-q8-ram", None),
    "prelude-sft-q8": ("prelude-9b-sft-v0.2-q8-think", None),
    "prelude-sft-q8-nothink": ("prelude-9b-sft-v0.2-q8-nothink", None),
    "flung-8b": ("flung-8b-bf16", None),
    "fake": ("stub-server-for-tests", None),
    # answers imported from the November head-to-head (no yaml file; they cannot be rerun)
    "legacy-r1-gemma-4-26b": ("gemma-4-26b-a4b-imported-2026-11", None),
    "legacy-r1-nemotron-3.5-bolt": ("nemotron-3.5-bolt-imported-2026-11", None),
    "legacy-r1-qwen3.8-27b": ("qwen3.8-27b-imported-2026-11", None),
}

GRADERS = {"legacy_h2h": "original_grade"}   # grade given by the original harness (auto + blind hand grading)

# 2026-12-14: the imported November answers were filed under the configs that reproduce their setup (same llama-swap
# entry, GGUF files and sampling; only the llama.cpp build differs, recorded per row). Applied by
# tools/history/merge_imported_2026_12.py; the imported rows keep their own spec and hash, with imported=1.
IMPORTED_MERGED = {
    "gemma-4-26b-a4b-imported-2026-11": "gemma-4-26b-a4b-q4km-mtp-llamaswap",
    "nemotron-3.5-bolt-imported-2026-11": "nemotron-3.5-bolt-74b-a9b-24gb-dflash-llamaswap",
    "qwen3.8-27b-imported-2026-11": "qwen3.8-27b-q4km-mtp-llamaswap",
    "qwen3.8-flash-next-imported-2026-11": "qwen3.8-flash-next-gsq-rco-q2-llamaswap",
}

# 2026-12-22: suites named for what they ask and split by kind of task. Old name -> the suites and collections that
# hold its tasks now. Task versions, reps and params are the same, so every answer still counts. Runs made before
# keep the old suite name (run.suite).
SUITES_2026_12_22 = {
    "core-skills": ["short-questions"],
    "core-math": ["short-math"],
    "core-reasoning": ["short-logic"],
    "core-coding": ["short-python"],
    "core-instructions": ["short-format-rules"],
    "core-honesty": ["short-fake-premises"],
    "core-vision": ["short-images"],
    "quality-all": ["written-explanations", "python-duration-parser"],
    "hard-coding": ["hard-tasks"],
    "hard-coding-32k": ["agent-small-repos", "contract-recall-1000-clauses"],
    "hard-coding-64k": ["agent-sql-spreadsheet", "hard-python-strings-literals", "contract-recall-2000-clauses"],
    "hard-coding-oneshot-64k": ["hard-python-regex-json-tilings"],
    "long-context-recall-64k": ["contract-recall-2000-clauses"],
}
