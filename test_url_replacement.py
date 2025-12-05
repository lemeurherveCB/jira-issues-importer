#!/usr/bin/env python3
"""Test script to verify Jira URL replacement with redirection service."""

import re
from collections import namedtuple

# Mock config object
Config = namedtuple('Config', ['redirection_service'])

def replace_jira_urls_with_redirection_service(s, config):
    """
    Replace Jira browse URLs with redirection service URLs if configured.
    Preserves query strings from the original URLs.
    Excludes links marked with 'original-jira-comment-link' class.

    Example: https://issues.jenkins.io/browse/JENKINS-123?focusedId=456
             -> https://issue-redirect.jenkins.io/issue/123?focusedId=456
    """
    if s is None or not config.redirection_service:
        return s if s is not None else ''

    # Pattern to match any Jira browse URL (with or without https://)
    # Uses negative lookbehind to exclude 'original-jira-comment-link' class links
    # Multiple lookbehinds handle cases with/without protocol in the href attribute
    pattern = (
        r'(?<!<a class="original-jira-comment-link" href=")'
        r'(?<!<a class="original-jira-comment-link" href="https://)'
        r'(?<!<a class="original-jira-comment-link" href="http://)'
        r'(?:https?://)?issues\.jenkins\.io/browse/[A-Z]+-(\d+)(\?[^\s<>"]*)?'
    )

    # Replace with redirection service URL + issue number + query string (if present)
    replacement = config.redirection_service + r'\1\2'

    return re.sub(pattern, replacement, s)


# Test cases
test_config = Config(redirection_service='https://issue-redirect.jenkins.io/issue/')

test_cases = [
    # Basic URL with https
    ('https://issues.jenkins.io/browse/JENKINS-123', 'https://issue-redirect.jenkins.io/issue/123'),

    # Basic URL with http
    ('http://issues.jenkins.io/browse/JENKINS-456', 'https://issue-redirect.jenkins.io/issue/456'),

    # URL without protocol
    ('issues.jenkins.io/browse/JENKINS-789', 'https://issue-redirect.jenkins.io/issue/789'),

    # Different project keys
    ('https://issues.jenkins.io/browse/INFRA-123', 'https://issue-redirect.jenkins.io/issue/123'),
    ('https://issues.jenkins.io/browse/SECURITY-456', 'https://issue-redirect.jenkins.io/issue/456'),

    # URL in text context
    ('See https://issues.jenkins.io/browse/JENKINS-123 for details', 'See https://issue-redirect.jenkins.io/issue/123 for details'),

    # Multiple URLs in same text
    ('Issue https://issues.jenkins.io/browse/JENKINS-1 and https://issues.jenkins.io/browse/INFRA-2',
     'Issue https://issue-redirect.jenkins.io/issue/1 and https://issue-redirect.jenkins.io/issue/2'),

    # URL in HTML link - should be replaced
    ('<a class="no-jira-link-rewrite" href="https://issues.jenkins.io/browse/JENKINS-123">link</a>',
     '<a class="no-jira-link-rewrite" href="https://issue-redirect.jenkins.io/issue/123">link</a>'),

    # URL with original-jira-comment-link class - should NOT be replaced
    ('<a class="original-jira-comment-link" href="https://issues.jenkins.io/browse/JENKINS-123">original link</a>',
     '<a class="original-jira-comment-link" href="https://issues.jenkins.io/browse/JENKINS-123">original link</a>'),

    # URL with original-jira-comment-link and query string - should NOT be replaced
    ('<a class="original-jira-comment-link" href="https://issues.jenkins.io/browse/INFRA-456?focusedId=789#comment-789">original comment</a>',
     '<a class="original-jira-comment-link" href="https://issues.jenkins.io/browse/INFRA-456?focusedId=789#comment-789">original comment</a>'),

    # Regular HTML link - should be replaced
    ('<a href="https://issues.jenkins.io/browse/JENKINS-999">JENKINS-999</a>',
     '<a href="https://issue-redirect.jenkins.io/issue/999">JENKINS-999</a>'),

    # URL with query string - single parameter
    ('https://issues.jenkins.io/browse/JENKINS-123?focusedId=456',
     'https://issue-redirect.jenkins.io/issue/123?focusedId=456'),

    # URL with query string - multiple parameters
    ('https://issues.jenkins.io/browse/INFRA-789?focusedId=456&page=com.atlassian.jira.plugin.system.issuetabpanels:comment-tabpanel',
     'https://issue-redirect.jenkins.io/issue/789?focusedId=456&page=com.atlassian.jira.plugin.system.issuetabpanels:comment-tabpanel'),

    # URL with query string in HTML link
    ('<a href="https://issues.jenkins.io/browse/JENKINS-123?focusedId=999#comment-999">comment link</a>',
     '<a href="https://issue-redirect.jenkins.io/issue/123?focusedId=999#comment-999">comment link</a>'),

    # URL with complex query string (from actual comment links)
    ('https://issues.jenkins.io/browse/INFRA-123?focusedId=457400&page=com.atlassian.jira.plugin.system.issuetabpanels%3Acomment-tabpanel#comment-457400',
     'https://issue-redirect.jenkins.io/issue/123?focusedId=457400&page=com.atlassian.jira.plugin.system.issuetabpanels%3Acomment-tabpanel#comment-457400'),

    # URL without query string followed by text
    ('https://issues.jenkins.io/browse/JENKINS-123 and more text',
     'https://issue-redirect.jenkins.io/issue/123 and more text'),

    # URL with query string followed by text
    ('https://issues.jenkins.io/browse/JENKINS-123?id=456 and more',
     'https://issue-redirect.jenkins.io/issue/123?id=456 and more'),
]

print("Testing Jira URL replacement...")
print("=" * 80)

all_passed = True
for i, (input_text, expected) in enumerate(test_cases, 1):
    result = replace_jira_urls_with_redirection_service(input_text, test_config)
    passed = result == expected
    all_passed = all_passed and passed

    status = "✓ PASS" if passed else "✗ FAIL"
    print(f"\nTest {i}: {status}")
    print(f"  Input:    {input_text}")
    print(f"  Expected: {expected}")
    if not passed:
        print(f"  Got:      {result}")

print("\n" + "=" * 80)
if all_passed:
    print("All tests passed! ✓")
else:
    print("Some tests failed! ✗")
    exit(1)
