import os
import requests
import time
import re
import json

from utils import fetch_labels_mapping, fetch_allowed_labels, convert_label


class Importer:
    _GITHUB_ISSUE_PREFIX = "INFRA-"
    _PLACEHOLDER_PREFIX = "@PSTART"
    _PLACEHOLDER_SUFFIX = "@PEND"
    _DEFAULT_TIME_OUT = 120.0

    def __init__(self, options, project):
        self.options = options
        self.project = project
        self.github_url = 'https://api.github.com/repos/%s/%s' % (
            self.options.account, self.options.repo)
        self.jira_issue_replace_patterns = {
            'https://issues.jenkins.io/browse/%s%s' % (self.project.name, r'-(\d+)'): r'\1',
            self.project.name + r'-(\d+)': Importer._GITHUB_ISSUE_PREFIX + r'\1',
            r'Issue (\d+)': Importer._GITHUB_ISSUE_PREFIX + r'\1'}
        self.headers = {
            'Accept': 'application/vnd.github.golden-comet-preview+json',
            'Authorization': f'token {options.accesstoken}'
        }

        self.labels_mapping = fetch_labels_mapping()
        self.approved_labels = fetch_allowed_labels()

        # Initialize list to collect issue information
        self.collected_issues_data = []

    def _find_jira_links(self, text):
        """
        Finds all Jira links in the given text.
        Returns a list of unique Jira links found.
        """
        if not text:
            return []

        jira_links = []

        # Pattern 1: Full Jira URLs like https://issues.jenkins.io/browse/INFRA-123
        full_url_pattern = r'https?://[^\s]+/browse/([A-Z]+-\d+)'
        full_urls = re.findall(full_url_pattern, text)
        jira_links.extend(full_urls)

        # Pattern 2: Project key format like INFRA-123
        project_key_pattern = self.project.name + r'-(\d+)'
        project_keys = re.findall(project_key_pattern, text)
        jira_links.extend([f'{self.project.name}-{key}' for key in project_keys])

        # Pattern 3: Issue 123 format
        issue_number_pattern = r'Issue (\d+)'
        issue_numbers = re.findall(issue_number_pattern, text)
        jira_links.extend([f'{self.project.name}-{num}' for num in issue_numbers])

        # Return unique links
        return list(set(jira_links))

    def import_milestones(self):
        """
        Imports the gathered project milestones into GitHub and remembers the created milestone ids
        """
        milestone_url = self.github_url + '/milestones'
        print('Importing milestones...', milestone_url)
        print

        # Check existing first
        existing = list()

        def get_milestone_list(url):
            return requests.get(url, headers=self.headers,
                                timeout=Importer._DEFAULT_TIME_OUT)

        def get_next_page_url(url):
            return url.replace('<', '').replace('>', '').replace('; rel="next"', '')

        milestone_pages = list()
        ms = get_milestone_list(milestone_url + '?state=all')
        milestone_pages.append(ms.json())

        if 'Link' in ms.headers:
            links = ms.headers['Link'].split(',')
            nextPageUrl = get_next_page_url(links[0])

            while nextPageUrl is not None:
                time.sleep(1)
                nextPageUrl = None

                for l in links:
                    if 'rel="next"' in l:
                        nextPageUrl = get_next_page_url(l)

                if nextPageUrl is not None:
                    ms = get_milestone_list(nextPageUrl)
                    links = ms.headers['Link'].split(',')
                    milestone_pages.append(ms.json())

        for ms_json in milestone_pages:
            for m in ms_json:
                print(self.project.get_milestones().keys())
                try:
                    if m['title'] in self.project.get_milestones().keys():
                        self.project.get_milestones()[m['title']] = m['number']
                        print(m['title'], 'found')
                        existing.append(m['title'])
                except TypeError:
                    pass

        # Export new ones
        for mkey in self.project.get_milestones().keys():
            if mkey in existing:
                continue

            data = {'title': mkey}
            r = requests.post(milestone_url, json=data, headers=self.headers,
                timeout=Importer._DEFAULT_TIME_OUT)

            # overwrite histogram data with the actual milestone id now
            if r.status_code == 201:
                content = r.json()
                self.project.get_milestones()[mkey] = content['number']
                print(mkey)


    def import_labels(self, colour_selector):
        """
        Imports the gathered project components and labels as labels into GitHub 
        """
        label_url = self.github_url + '/labels'
        print('Importing labels...', label_url)
        print()

        for lkey in self.project.get_all_labels().keys():

            prefixed_lkey = lkey.lower()
            # prefix component
            if os.getenv('JIRA_MIGRATION_INCLUDE_COMPONENT_IN_LABELS', 'true') == 'true':
                if lkey in self.project.get_components().keys():
                    prefixed_lkey = 'jira-component:' + prefixed_lkey

            prefixed_lkey = convert_label(prefixed_lkey, self.labels_mapping, self.approved_labels)
            if prefixed_lkey is None:
                continue

            data = {'name': prefixed_lkey,
                    'color': colour_selector.get_colour(lkey)}
            r = requests.post(label_url, json=data, headers=self.headers, timeout=Importer._DEFAULT_TIME_OUT)
            if r.status_code == 201:
                print(lkey + '->' + prefixed_lkey)
            else:
                print('Failure importing label ' + prefixed_lkey,
                      r.status_code, r.content, r.headers)

    def import_issues(self, start_from_count):
        """
        Starts the issue import into GitHub:
        First the milestone id is captured for the issue.
        Then JIRA issue relationships are converted into comments.
        After that, the comments are taken out of the issue and 
        references to JIRA issues in comments are replaced with a placeholder    
        """
        print('Importing issues...')

        count = 0

        for issue in self.project.get_issues():
            if start_from_count > count:
                count += 1
                continue

            print("Index = ", count)

            if 'milestone_name' in issue:
                issue['milestone'] = self.project.get_milestones()[
                    issue['milestone_name']]
                del issue['milestone_name']

            self.convert_relationships_to_comments(issue)

            issue_comments = issue['comments']
            del issue['comments']
            comments = []
            for comment in issue_comments:
                comments.append(
                    dict((k, self._replace_jira_with_github_id(v)) for k, v in comment.items()))

            self.import_issue_with_comments(issue, comments)
            count += 1

        # Save collected data to JSON after all issues are imported
        self.save_collected_data_to_json()

        # Post-process to rewrite Jira links to GitHub links
        print('\nPost-processing: Rewriting Jira links to GitHub links...')
        self.post_process_rewrite_jira_links()

    def _collect_issue_data(self, issue, comments):
        """
        Collects issue information including metadata, attachments, comments, and Jira links.
        Returns a dictionary with all the collected information.
        """
        # Find Jira links in issue body
        body_jira_links = self._find_jira_links(issue.get('body', ''))

        # Extract attachment names from the issue body
        # Attachments are embedded in markdown format like [filename](url)
        from urllib.parse import unquote
        attachment_names = []
        attachment_pattern = r'/secure/attachment/\d+/([^)]+)\)'
        attachment_matches = re.findall(attachment_pattern, issue.get('body', ''))
        attachment_names = [unquote(match) for match in attachment_matches]

        # Collect comment information
        comment_data = []
        for comment in comments:
            comment_body = comment.get('body', '')

            # Extract comment author from the HTML comment references
            author_match = re.search(r'<!-- \[comment_author=([^\]]+)\] -->', comment_body)
            comment_author = author_match.group(1) if author_match else 'Unknown'

            # Extract Jira comment ID from the HTML comment references
            comment_id_match = re.search(r'<!-- \[jira_comment_id=([^\]]+)\] -->', comment_body)
            jira_comment_id = comment_id_match.group(1) if comment_id_match else None

            # Find Jira links in comment
            comment_jira_links = self._find_jira_links(comment_body)

            comment_info = {
                'jira_comment_id': jira_comment_id,
                'author': comment_author,
                'created_at': comment.get('created_at', ''),
                'has_jira_links': len(comment_jira_links) > 0,
                'jira_links': comment_jira_links
            }
            comment_data.append(comment_info)

        # Collect all metadata from the issue
        issue_data = {
            'key': issue.get('key', ''),
            'title': issue.get('title', ''),
            'created_at': issue.get('created_at', ''),
            'updated_at': issue.get('updated_at', ''),
            'closed_at': issue.get('closed_at', ''),
            'closed': issue.get('closed', False),
            'labels': issue.get('labels', []),
            'milestone': issue.get('milestone', None),
            'attachments': attachment_names,
            'body_has_jira_links': len(body_jira_links) > 0,
            'body_jira_links': body_jira_links,
            'comments': comment_data
        }

        return issue_data

    def import_issue_with_comments(self, issue, comments):
        """
        Imports a single issue with its comments into GitHub.
        Importing via GitHub's normal Issue API quickly triggers anti-abuse rate limits.
        So their unofficial Issue Import API is used instead:
        https://gist.github.com/jonmagic/5282384165e0f86ef105
        This is a two-step process:
        First the issue with the comments is pushed to GitHub asynchronously.
        Then GitHub is pulled in a loop until the issue import is completed.
        Finally the issue github is noted.
        """
        print('Issue ', issue['key'])
        print('Labels', issue['labels'])
        jira_key = issue['key']

        # Collect issue data before modifying the issue dict
        collected_data = self._collect_issue_data(issue, comments)
        self.collected_issues_data.append(collected_data)

        del issue['key']

        response = self.upload_github_issue(issue, comments)
        status_url = response.json()['url']
        gh_issue_url = self.wait_for_issue_creation(status_url).json()['issue_url']
        gh_issue_id = int(gh_issue_url.split('/')[-1])
        issue['githubid'] = gh_issue_id
        issue['key'] = jira_key

        # Add GitHub issue ID to the collected data
        self.collected_issues_data[-1]['github_issue_id'] = gh_issue_id

        # Fetch GitHub comment IDs and add them to collected data
        self._fetch_and_add_github_comment_ids(gh_issue_id)

        jira_gh = f"{jira_key}:{gh_issue_id}\n"
        with open('jira-keys-to-github-id.txt', 'a') as f:
            f.write(jira_gh)

    def _fetch_and_add_github_comment_ids(self, gh_issue_id):
        """
        Fetches GitHub comment IDs for the given issue and adds them to the collected data.
        Comments are mapped by order since GitHub preserves the order they were created.
        """
        comments_url = f'{self.github_url}/issues/{gh_issue_id}/comments'
        try:
            response = requests.get(comments_url, headers=self.headers, timeout=Importer._DEFAULT_TIME_OUT)
            if response.status_code == 200:
                github_comments = response.json()
                # Map GitHub comment IDs to our collected comments (by order)
                collected_comments = self.collected_issues_data[-1]['comments']
                for i, gh_comment in enumerate(github_comments):
                    if i < len(collected_comments):
                        collected_comments[i]['github_comment_id'] = gh_comment['id']
            else:
                print(f'Warning: Could not fetch comments for issue {gh_issue_id}, status: {response.status_code}')
        except Exception as e:
            print(f'Warning: Error fetching comments for issue {gh_issue_id}: {str(e)}')

    def save_collected_data_to_json(self, filename='collected-issues-data.json'):
        """
        Saves the collected issue data to a JSON file.
        """
        with open(filename, 'w', encoding='utf-8') as f:
            json.dump(self.collected_issues_data, f, indent=2, ensure_ascii=False)
        print(f'\nCollected data saved to {filename}')
        print(f'Total issues collected: {len(self.collected_issues_data)}')

    def _build_jira_to_github_mapping(self):
        """
        Builds mappings from Jira to GitHub:
        - jira_key -> github_issue_id
        - (jira_key, jira_comment_id) -> github_comment_id (only for comments with Jira links)
        """
        issue_mapping = {}
        comment_mapping = {}

        for issue_data in self.collected_issues_data:
            jira_key = issue_data.get('key')
            github_issue_id = issue_data.get('github_issue_id')

            if jira_key and github_issue_id:
                issue_mapping[jira_key] = github_issue_id

                # Build comment mapping - only for comments that have Jira links
                for comment_data in issue_data.get('comments', []):
                    # Only include comments that have Jira links
                    if not comment_data.get('has_jira_links', False):
                        continue

                    jira_comment_id = comment_data.get('jira_comment_id')
                    github_comment_id = comment_data.get('github_comment_id')

                    if jira_comment_id and github_comment_id:
                        comment_mapping[(jira_key, jira_comment_id)] = github_comment_id

        return issue_mapping, comment_mapping

    def _rewrite_jira_links_in_text(self, text, issue_mapping, comment_mapping):
        """
        Rewrites Jira issue and comment links in the text to GitHub links.
        Preserves links marked with class="no-jira-link-rewrite".
        Returns the modified text and a list of rewrites made.
        """
        if not text:
            return text, []

        modified_text = text
        rewrites = []

        # Find all Jira issue keys in the text (excluding those in no-jira-link-rewrite)
        for jira_key, github_issue_id in issue_mapping.items():
            # Pattern 1: Full Jira URLs that are NOT marked with no-jira-link-rewrite
            # Match: href="https://issues.jenkins.io/browse/INFRA-123"
            # Don't match: class="no-jira-link-rewrite" href="https://issues.jenkins.io/browse/INFRA-123"

            # Find all href with Jira URLs
            url_pattern = rf'(<a[^>]*?)href="(https?://[^\s"]+/browse/{re.escape(jira_key)}(?!\?focusedId)[^"]*)"'

            def replace_url(match):
                anchor_start = match.group(1)
                url = match.group(2)

                # Check if this anchor has no-jira-link-rewrite class
                if 'class="no-jira-link-rewrite"' in anchor_start or 'class=\'no-jira-link-rewrite\'' in anchor_start:
                    return match.group(0)  # Don't rewrite

                # Rewrite the URL to GitHub issue reference
                github_link = f'#{github_issue_id}'
                rewrites.append(f'{jira_key} URL -> #{github_issue_id}')
                return f'{anchor_start}href="{github_link}"'

            modified_text = re.sub(url_pattern, replace_url, modified_text)

            # Pattern 2: Standalone project key references (e.g., INFRA-123 in plain text)
            # But avoid replacing inside HTML tags or URLs
            standalone_pattern = rf'(?<!href=")(?<!/)(?<![A-Z-])\b{re.escape(jira_key)}\b(?!["\w/-])'

            def check_not_in_no_rewrite(match):
                # Get surrounding context to check if it's in a no-jira-link-rewrite link
                start = max(0, match.start() - 100)
                end = min(len(modified_text), match.end() + 100)
                context = modified_text[start:end]

                # Simple check: if we're inside a no-jira-link-rewrite link, skip
                before = modified_text[start:match.start()]
                if 'no-jira-link-rewrite' in before and '<a' in before and '</a>' not in before:
                    return match.group(0)

                github_link = f'#{github_issue_id}'
                if not any(f'{jira_key}' in r and f'#{github_issue_id}' in r for r in rewrites):
                    rewrites.append(f'{jira_key} -> #{github_issue_id}')
                return github_link

            modified_text = re.sub(standalone_pattern, check_not_in_no_rewrite, modified_text)

        return modified_text, rewrites

    def _update_github_issue_body(self, github_issue_id, new_body):
        """
        Updates the body of a GitHub issue.
        """
        issue_url = f'{self.github_url}/issues/{github_issue_id}'
        try:
            data = {'body': new_body}
            response = requests.patch(issue_url, json=data, headers=self.headers,
                                     timeout=Importer._DEFAULT_TIME_OUT)
            if response.status_code == 200:
                return True
            else:
                print(f'Warning: Failed to update issue #{github_issue_id}, status: {response.status_code}')
                return False
        except Exception as e:
            print(f'Warning: Error updating issue #{github_issue_id}: {str(e)}')
            return False

    def _update_github_comment(self, comment_id, new_body):
        """
        Updates the body of a GitHub comment.
        """
        comment_url = f'{self.github_url}/issues/comments/{comment_id}'
        try:
            data = {'body': new_body}
            response = requests.patch(comment_url, json=data, headers=self.headers,
                                     timeout=Importer._DEFAULT_TIME_OUT)
            if response.status_code == 200:
                return True
            else:
                print(f'Warning: Failed to update comment #{comment_id}, status: {response.status_code}')
                return False
        except Exception as e:
            print(f'Warning: Error updating comment #{comment_id}: {str(e)}')
            return False

    def post_process_rewrite_jira_links(self):
        """
        Post-processes all imported issues and comments to rewrite Jira links to GitHub links.
        Only processes comments that contain Jira links.
        Preserves links marked with class="no-jira-link-rewrite".
        """
        # Build mappings
        issue_mapping, comment_mapping = self._build_jira_to_github_mapping()
        print(f'Built mappings: {len(issue_mapping)} issues, {len(comment_mapping)} comments with Jira links')

        total_issues_updated = 0
        total_comments_updated = 0
        total_rewrites = 0

        for issue_data in self.collected_issues_data:
            github_issue_id = issue_data.get('github_issue_id')
            if not github_issue_id:
                continue

            # Fetch and update issue body
            issue_url = f'{self.github_url}/issues/{github_issue_id}'
            try:
                response = requests.get(issue_url, headers=self.headers, timeout=Importer._DEFAULT_TIME_OUT)
                if response.status_code == 200:
                    current_body = response.json().get('body', '')
                    new_body, rewrites = self._rewrite_jira_links_in_text(current_body, issue_mapping, comment_mapping)

                    if rewrites:
                        if self._update_github_issue_body(github_issue_id, new_body):
                            total_issues_updated += 1
                            total_rewrites += len(rewrites)
                            print(f'Updated issue #{github_issue_id} ({issue_data.get("key")}): {len(rewrites)} link(s) rewritten')
                else:
                    print(f'Warning: Could not fetch issue #{github_issue_id}')
            except Exception as e:
                print(f'Warning: Error processing issue #{github_issue_id}: {str(e)}')

            # Process comments - only those with Jira links
            for comment_data in issue_data.get('comments', []):
                # Skip comments without Jira links
                if not comment_data.get('has_jira_links', False):
                    continue

                github_comment_id = comment_data.get('github_comment_id')
                if not github_comment_id:
                    continue

                comment_url = f'{self.github_url}/issues/comments/{github_comment_id}'
                try:
                    response = requests.get(comment_url, headers=self.headers, timeout=Importer._DEFAULT_TIME_OUT)
                    if response.status_code == 200:
                        current_body = response.json().get('body', '')
                        new_body, rewrites = self._rewrite_jira_links_in_text(current_body, issue_mapping, comment_mapping)

                        if rewrites:
                            if self._update_github_comment(github_comment_id, new_body):
                                total_comments_updated += 1
                                total_rewrites += len(rewrites)
                                print(f'Updated comment #{github_comment_id}: {len(rewrites)} link(s) rewritten')
                except Exception as e:
                    print(f'Warning: Error processing comment #{github_comment_id}: {str(e)}')

                # Small delay to avoid rate limiting
                time.sleep(0.3)

        print(f'\nPost-processing complete:')
        print(f'  - Issues updated: {total_issues_updated}')
        print(f'  - Comments updated: {total_comments_updated}')
        print(f'  - Total link rewrites: {total_rewrites}')

    def upload_github_issue(self, issue, comments):
        """
        Uploads a single issue to GitHub asynchronously with the Issue Import API.
        """
        issue_url = self.github_url + '/import/issues'
        issue_data = {'issue': issue, 'comments': comments}
        response = requests.post(issue_url, json=issue_data, headers=self.headers, 
            timeout=Importer._DEFAULT_TIME_OUT)
        if response.status_code == 202:
            return response
        elif response.status_code == 422:
            raise RuntimeError(
                "Initial import validation failed for issue '{}' due to the "
                "following errors:\n{}".format(issue['title'], response.json())
            )
        else:
            raise RuntimeError(
                "Failed to POST issue: '{}' due to unexpected HTTP status code: {}\nerrors:\n{}"
                .format(issue['title'], response.status_code, response.json())
            )

    def wait_for_issue_creation(self, status_url):
        """
        Check the status of a GitHub issue import.
        If the status is 'pending', it sleeps, then rechecks until the status is
        either 'imported' or 'failed'.
        """
        while True:  # keep checking until status is something other than 'pending'
            time.sleep(3)
            response = requests.get(status_url, headers=self.headers, 
                timeout=Importer._DEFAULT_TIME_OUT)
            if response.status_code == 404:
                continue
            elif response.status_code != 200:
                raise RuntimeError(
                    "Failed to check GitHub issue import status url: {} due to unexpected HTTP status code: {}"
                    .format(status_url, response.status_code)
                )

            status = response.json()['status']
            if status != 'pending':
                break

        if status == 'imported':
            print("Imported Issue:", response.json()['issue_url'].replace('api.github.com/repos/', 'github.com/'))
        elif status == 'failed':
            raise RuntimeError(
                "Failed to import GitHub issue due to the following errors:\n{}"
                .format(response.json())
            )
        else:
            raise RuntimeError(
                "Status check for GitHub issue import returned unexpected status: '{}'"
                .format(status)
            )
        return response

    def convert_relationships_to_comments(self, issue):
        duplicates = issue['duplicates']
        is_duplicated_by = issue['is-duplicated-by']
        relates_to = issue['is-related-to']
        depends_on = issue['depends-on']
        blocks = issue['blocks']
        try:
            epic_link = issue['epic-link']
        except (AttributeError, KeyError):
            epic_link = None

        for duplicate_item in duplicates:
            issue['comments'].append(
                {"body": f'<i>[Duplicates: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(duplicate_item) + '">' + self._replace_jira_with_github_id(duplicate_item) + '</a>]</i>'})

        for is_duplicated_by_item in is_duplicated_by:
            issue['comments'].append(
                {"body": f'<i>[Originally duplicated by: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(is_duplicated_by_item) + '">' + self._replace_jira_with_github_id(is_duplicated_by_item) + '</a>]</i>'})

        for relates_to_item in relates_to:
            issue['comments'].append(
                {"body": f'<i>[Originally related to: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(relates_to_item) + '">' + self._replace_jira_with_github_id(relates_to_item) + '</a>]</i>'})

        for depends_on_item in depends_on:
            issue['comments'].append(
                {"body": f'<i>[Originally depends on: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(depends_on_item) + '">' + self._replace_jira_with_github_id(depends_on_item) + '</a>]</i>'})

        for blocks_item in blocks:
            issue['comments'].append(
                {"body": f'<i>[Originally blocks: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(blocks_item) + '">' + self._replace_jira_with_github_id(blocks_item) + '</a>]</i>'})

        if epic_link:
            issue['comments'].append(
                {"body": f'<i>[Epic: <a href="https://github.com/{self.options.account}/{self.options.repo}/issues?q=in%3Atitle%20' + self._replace_jira_with_github_id(epic_link) + '%20label%3Aepic">' + self._replace_jira_with_github_id(epic_link) + '</a>]</i>'})

        del issue['duplicates']
        del issue['is-duplicated-by']
        del issue['is-related-to']
        del issue['depends-on']
        del issue['blocks']
        try:
            del issue['epic-link']
        except KeyError:
            pass

    def _replace_jira_with_github_id(self, text):
        result = text
        # for pattern, replacement in self.jira_issue_replace_patterns.items():
        #     result = re.sub(pattern, Importer._PLACEHOLDER_PREFIX +
        #                     replacement + Importer._PLACEHOLDER_SUFFIX, result)
        return result

    # def post_process_comments(self):
    #     """
    #     Starts post-processing all issue comments.
    #     """
    #     comment_url = self.github_url + '/issues/comments'
    #     self._post_process_comments(comment_url)

    # def _post_process_comments(self, url):
    #     """
    #     Paginates through all issue comments and replaces the issue id placeholders with the correct issue ids.
    #     """
    #     print("listing comments using " + url)
    #     response = requests.get(url, headers=self.headers,
    #         timeout=Importer._DEFAULT_TIME_OUT)
    #     if response.status_code != 200:
    #         raise RuntimeError(
    #             "Failed to list all comments due to unexpected HTTP status code: {}".format(
    #                 response.status_code)
    #         )

    #     comments = response.json()
    #     for comment in comments:
    #         print("handling comment " + comment['url'])
    #         body = comment['body']
    #         if Importer._PLACEHOLDER_PREFIX in body:
    #             newbody = self._replace_github_id_placeholder(body)
    #             self._patch_comment(comment['url'], newbody)
    #     try:
    #         next_comments = response.links["next"]
    #         if next_comments:
    #             next_url = next_comments['url']
    #             self._post_process_comments(next_url)
    #     except KeyError:
    #         print('no more pages for comments: ')
    #         for key, value in response.links.items():
    #             print(key)
    #             print(value)

    def _replace_github_id_placeholder(self, text):
        result = text
        # pattern = Importer._PLACEHOLDER_PREFIX + Importer._GITHUB_ISSUE_PREFIX + \
        #     r'(\d+)' + Importer._PLACEHOLDER_SUFFIX
        # result = re.sub(pattern, Importer._GITHUB_ISSUE_PREFIX + r'\1', result)
        # pattern = Importer._PLACEHOLDER_PREFIX + \
        #     r'(\d+)' + Importer._PLACEHOLDER_SUFFIX
        # result = re.sub(pattern, r'\1', result)
        return result

    # def _patch_comment(self, url, body):
    #     """
    #     Patches a single comment body of a Github issue.
    #     """
    #     print("patching comment " + url)
    #     # print("new body:" + body)
    #     patch_data = {'body': body}
    #     # print(patch_data)
    #     response = requests.patch(url, json=patch_data, headers=self.headers,
    #         timeout=Importer._DEFAULT_TIME_OUT)
    #     if response.status_code != 200:
    #         raise RuntimeError(
    #             "Failed to patch comment {} due to unexpected HTTP status code: {} ; text: {}".format(
    #                 url, response.status_code, response.text)
    #         )
