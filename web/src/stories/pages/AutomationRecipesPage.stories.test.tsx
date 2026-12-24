import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, render } from '@testing-library/react';
import { AutomationRecipesPage, type AutomationRecipesPageProps } from '../../components/pages/AutomationRecipesPage';
import { ToastProvider } from '../../components/primitives/Toast';
import * as stories from './AutomationRecipesPage.stories';

type StoryWithArgs = { args?: Record<string, unknown> };

describe('AutomationRecipesPage Storybook state matrix', () => {
  afterEach(() => vi.restoreAllMocks());

  it('publishes the authorized-recipients and blocked-send stories', () => {
    expect(stories.OperationsAuthorizedEmpty).toBeDefined();
    expect(stories.AuthorizedRecipients).toBeDefined();
    expect(stories.AuthorizedRecipientsLoading).toBeDefined();
    expect(stories.AuthorizedRecipientsEmpty).toBeDefined();
    expect(stories.AuthorizedRecipientsError).toBeDefined();
    expect(stories.AuthorizedRecipientsDenied).toBeDefined();
    expect(stories.TestSendEmpty).toBeDefined();
    expect(stories.OperationsPartial).toBeDefined();
    expect(stories.MultichannelConfiguration).toBeDefined();
    expect(stories.Preview).toBeDefined();
    expect(stories.AuthorizedRecipients.play).toBeDefined();
    expect(stories.TestSendEmpty.play).toBeDefined();
    expect(stories.MultichannelConfiguration.play).toBeDefined();
    expect(stories.Preview.play).toBeDefined();
  });

  it('passes explicit mocks for every page data source so stories never fetch unmocked', () => {
    const baseArgs = ((stories.default as unknown as StoryWithArgs).args ?? {});
    const storyEntries = Object.entries(stories).filter(([name, value]) => name !== 'default' && value && typeof value === 'object' && 'args' in (value as object));
    expect(storyEntries.length).toBeGreaterThan(0);
    for (const [, story] of storyEntries) {
      const args = { ...baseArgs, ...((story as StoryWithArgs).args ?? {}) };
      for (const loader of ['loadRecipes', 'loadInstallations', 'loadMetaTemplates', 'loadNotificationOperations', 'loadAuthorizedRecipients', 'saveAuthorizedRecipients']) {
        expect(typeof args[loader], `${loader} must be mocked`).toBe('function');
      }
    }
  });

  it('renders every story without an unmocked fetch on mount', async () => {
    const fetchMock = vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
      throw new Error(`unmocked fetch ${String(input)}`);
    });
    const baseArgs = ((stories.default as unknown as StoryWithArgs).args ?? {});
    const storyEntries = Object.entries(stories).filter(([name, value]) => name !== 'default' && value && typeof value === 'object' && 'args' in (value as object));
    for (const [name, story] of storyEntries) {
      const args = { ...baseArgs, ...((story as StoryWithArgs).args ?? {}) } as unknown as AutomationRecipesPageProps;
      const view = render(<ToastProvider><AutomationRecipesPage {...args} /></ToastProvider>);
      await act(async () => { await Promise.resolve(); });
      expect(fetchMock, `${name} must not fetch unmocked`).not.toHaveBeenCalled();
      view.unmount();
    }
  });
});
