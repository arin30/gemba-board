// The page shell: the top bar, the menu at the side, the account menu, and the header of the page.
// templates/board.html and templates/navigation.html draw the same shell for the pages that the server makes.
import type { ComponentType, ReactNode } from "react";
import Badge from "@atlaskit/badge";
import Breadcrumbs, { BreadcrumbsItem } from "@atlaskit/breadcrumbs";
import { DropdownItem, DropdownItemGroup } from "@atlaskit/dropdown-menu";
import { DropdownMenu } from "@atlaskit/dropdown-menu/dropdown-menu";
import Heading from "@atlaskit/heading";
import AngleBracketsIcon from "@atlaskit/icon/core/angle-brackets";
import BoardIcon from "@atlaskit/icon/core/board";
import ChartBarIcon from "@atlaskit/icon/core/chart-bar";
import ChartTrendUpIcon from "@atlaskit/icon/core/chart-trend-up";
import CommentIcon from "@atlaskit/icon/core/comment";
import AutomationIcon from "@atlaskit/icon/core/automation";
import DepartmentIcon from "@atlaskit/icon/core/department";
import FilterIcon from "@atlaskit/icon/core/filter";
import PulseIcon from "@atlaskit/icon/core/pulse";
import QuestionCircleIcon from "@atlaskit/icon/core/question-circle";
import RoadmapIcon from "@atlaskit/icon/core/roadmap";
import SettingsIcon from "@atlaskit/icon/core/settings";
import ShieldIcon from "@atlaskit/icon/core/shield";
import TaskIcon from "@atlaskit/icon/core/task";
import UploadIcon from "@atlaskit/icon/core/upload";
import WarningIcon from "@atlaskit/icon/core/warning";
import Lozenge from "@atlaskit/lozenge";
import { Main } from "@atlaskit/navigation-system/layout/main";
import { Root } from "@atlaskit/navigation-system/layout/root";
import { SideNav, SideNavBody, SideNavHeader, SideNavToggleButton } from "@atlaskit/navigation-system/layout/side-nav";
import { TopNav, TopNavEnd, TopNavMiddle, TopNavStart } from "@atlaskit/navigation-system/layout/top-nav";
import { CustomTitle, Help, Profile } from "@atlaskit/navigation-system/top-nav-items";
import { Box, Inline, Show, Stack, Text } from "@atlaskit/primitives/compiled";
import { LinkMenuItem } from "@atlaskit/side-nav-items/link-menu-item";
import { MenuList } from "@atlaskit/side-nav-items/menu-list";
import { MenuSection, MenuSectionHeading } from "@atlaskit/side-nav-items/menu-section";
import Textfield from "@atlaskit/textfield";
import { token } from "@atlaskit/tokens";
import type * as api from "./api";

// The board's form routes accept a form post only, so the page builds a form and sends it.
function post(action: string, fields: Record<string, string>) {
  const form = document.createElement("form");
  form.method = "post";
  form.action = action;
  for (const [name, value] of Object.entries(fields)) {
    const input = document.createElement("input");
    input.type = "hidden";
    input.name = name;
    input.value = value;
    form.append(input);
  }
  document.body.append(form);
  form.submit();
}

// The menu marks the link of the page that the reader sees. A page adds its filters to the address, so the Factory
// floor compares only the view, Measures compares only the area, and the Roadmap compares only the page.
function isCurrent(href: string) {
  // The page of one work item belongs to the factory floor.
  if (location.pathname.startsWith("/work/")) return href === "/";
  const link = new URL(href, location.href);
  const here = new URLSearchParams(location.search);
  if (link.pathname !== location.pathname) return false;
  // The completed to-dos are a part of My actions.
  if (link.pathname === "/") return link.searchParams.get("view") === (here.get("view") === "completed" ? "actions" : here.get("view"));
  if (link.pathname === "/measures") return link.searchParams.get("area") === here.get("area");
  // The Code page names the copy and the file in its address.
  if (link.pathname === "/roadmap" || link.pathname === "/code") return true;
  return link.search === location.search;
}

function MenuLink(props: { href: string; icon: ComponentType<{ label: string }>; count?: number; children: string }) {
  return (
    <LinkMenuItem
      href={props.href}
      isSelected={isCurrent(props.href)}
      elemBefore={<props.icon label="" />}
      elemAfter={props.count ? <Badge>{props.count}</Badge> : undefined}
    >
      {props.children}
    </LinkMenuItem>
  );
}

function Menu({ shell }: { shell: api.Shell }) {
  return (
    <MenuList>
      <MenuSection isMenuListItem>
        <MenuSectionHeading>Work</MenuSectionHeading>
        <MenuList>
          <MenuLink href="/" icon={BoardIcon}>Factory floor</MenuLink>
          <MenuLink href="/?view=triage" icon={FilterIcon} count={shell.triage}>New requests</MenuLink>
          <MenuLink href="/?view=actions" icon={TaskIcon} count={shell.actions}>My actions</MenuLink>
          {shell.can_operate && <MenuLink href="/factory/talk" icon={CommentIcon}>Talk to the factory</MenuLink>}
          {shell.can_operate && <MenuLink href="/plans" icon={UploadIcon}>Plans</MenuLink>}
          {shell.can_operate && <MenuLink href="/code" icon={AngleBracketsIcon}>Code</MenuLink>}
          <MenuLink href="/roadmap" icon={RoadmapIcon}>Roadmap</MenuLink>
          <MenuLink href="/improvements" icon={ChartTrendUpIcon}>Improvements</MenuLink>
        </MenuList>
      </MenuSection>
      <MenuSection isMenuListItem>
        <MenuSectionHeading>Measures</MenuSectionHeading>
        <MenuList>
          <MenuLink href="/measures?area=QA" icon={ShieldIcon}>Quality</MenuLink>
          <MenuLink href="/measures?area=Factory%20flow" icon={PulseIcon}>Factory flow</MenuLink>
          <MenuLink href="/measures?area=Usage" icon={ChartBarIcon}>Usage</MenuLink>
        </MenuList>
      </MenuSection>
      <MenuSection isMenuListItem>
        <MenuSectionHeading>Manage</MenuSectionHeading>
        <MenuList>
          <MenuLink href="/departments" icon={DepartmentIcon}>Departments</MenuLink>
          {shell.alerts !== null && <MenuLink href="/agents" icon={AutomationIcon}>Agents</MenuLink>}
          {shell.alerts !== null && <MenuLink href="/alerts" icon={WarningIcon} count={shell.alerts}>Alerts</MenuLink>}
          <MenuLink href="/operations" icon={SettingsIcon}>Settings</MenuLink>
          <MenuLink href="/help" icon={QuestionCircleIcon}>Help</MenuLink>
        </MenuList>
      </MenuSection>
    </MenuList>
  );
}

function ProjectSwitch({ shell }: { shell: api.Shell }) {
  if (shell.projects.length < 2) return <Text color="color.text.subtle">Project {shell.project}</Text>;
  return (
    <DropdownMenu trigger={`Project ${shell.project}`} shouldRenderToParent>
      <DropdownItemGroup>
        {shell.projects.map((project) => (
          <DropdownItem key={project} isSelected={project === shell.project} onClick={() => post("/project", { csrf: shell.csrf, project })}>
            {project}
          </DropdownItem>
        ))}
      </DropdownItemGroup>
    </DropdownMenu>
  );
}

function AccountMenu({ shell }: { shell: api.Shell }) {
  return (
    <DropdownMenu
      shouldRenderToParent
      trigger={({ triggerRef, ...props }) => <Profile ref={triggerRef} label="Account" {...props} />}
    >
      <DropdownItemGroup title={shell.role ? `${shell.user} · ${shell.role}` : shell.user}>
        {shell.can_set_personal && <DropdownItem href="/personal-settings">Personal settings</DropdownItem>}
        <DropdownItem onClick={() => post("/logout", { csrf: shell.csrf })}>Sign out</DropdownItem>
      </DropdownItemGroup>
    </DropdownMenu>
  );
}

const sectionStart = { Work: "/", Measures: "/measures?area=QA", Manage: "/departments" };

// When the page got its data from the board. Each React page shows this beside its heading.
function Updated(props: { at: Date; current: boolean }) {
  const time = props.at.toLocaleTimeString();
  return (
    <Inline space="space.100" alignBlock="center">
      <span
        style={{ width: 8, height: 8, borderRadius: "50%", background: token(props.current ? "color.icon.success" : "color.icon.warning") }}
      />
      {props.current ? (
        <Text color="color.text.subtle">Live · updated {time}</Text>
      ) : (
        <Text color="color.text.warning" weight="bold">Not current since {time}</Text>
      )}
    </Inline>
  );
}

export default function Shell(props: {
  shell: api.Shell;
  section: keyof typeof sectionStart;
  title: string;
  updated: Date; // the time of the last load that passed
  current: boolean; // false when the last load failed
  still?: boolean; // the text of the page does not change, so the header shows no load time and no count of agents
  wide?: boolean; // the page fills the window below the page header and scrolls in itself, so the content area does not scroll
  children: ReactNode;
}) {
  const { shell } = props;
  const header = (
    <Stack space={props.wide ? "space.100" : "space.200"}>
      {/* A wide page gives the room of the breadcrumbs to its content. */}
      {!props.wide && (
        <Breadcrumbs>
          <BreadcrumbsItem href={sectionStart[props.section]} text={props.section} />
          <BreadcrumbsItem text={shell.project} />
        </Breadcrumbs>
      )}
      <Inline space="space.200" alignBlock="center" spread="space-between" shouldWrap>
        <Heading size="large" as="h1">{props.title}</Heading>
        {!(props.still && props.current) && <Updated at={props.updated} current={props.current} />}
      </Inline>
      <Inline space="space.200" shouldWrap>
        {!props.still && shell.working !== null && <Text color="color.text.subtle">{shell.working} agent{shell.working === 1 ? "" : "s"} working</Text>}
        {shell.unprotected !== null && shell.unprotected > 0 && (
          <Text weight="bold">
            Records saved only on this board, not yet independently protected: {shell.unprotected}, the oldest since {shell.unprotected_since}
          </Text>
        )}
        {shell.update && <Text weight="bold">A newer version of the board exists. Stop the board, run .venv/bin/gemba update in its folder, and start it again.</Text>}
      </Inline>
    </Stack>
  );
  return (
    <Root>
      <TopNav>
        <TopNavStart sideNavToggleButton={<SideNavToggleButton collapseLabel="Collapse the menu" expandLabel="Expand the menu" />}>
          <CustomTitle>Gemba Factory</CustomTitle>
        </TopNavStart>
        <TopNavMiddle>
          <form role="search" method="get" action="/search">
            <Textfield
              name="q"
              type="search"
              maxLength={160}
              placeholder="Search work"
              aria-label="Search work"
              isCompact
              // On the Search page, the field shows the text that the reader searched for.
              defaultValue={location.pathname === "/search" ? new URLSearchParams(location.search).get("q") ?? "" : ""}
            />
          </form>
        </TopNavMiddle>
        <TopNavEnd>
          <Show above="sm">
            <Inline space="space.150" alignBlock="center">
              {shell.actions > 0 && <a href="/?view=actions">My actions <Badge appearance="primary">{shell.actions}</Badge></a>}
              <Lozenge appearance={shell.autopilot_on ? "success" : "default"}>Autopilot {shell.autopilot_on ? "on" : "off"}</Lozenge>
            </Inline>
          </Show>
          <Help label="Help" onClick={() => location.assign("/help")} />
          <AccountMenu shell={shell} />
        </TopNavEnd>
      </TopNav>
      <SideNav>
        <SideNavHeader><ProjectSwitch shell={shell} /></SideNavHeader>
        <SideNavBody><Menu shell={shell} /></SideNavBody>
      </SideNav>
      <Main id="content">
        {props.wide ? (
          <div style={{ height: "100%", display: "flex", flexDirection: "column" }}>
            <Box paddingInline="space.300" paddingBlock="space.150">{header}</Box>
            {props.children}
          </div>
        ) : (
          <Box padding="space.300">
            <Stack space="space.200">
              {header}
              {props.children}
            </Stack>
          </Box>
        )}
      </Main>
    </Root>
  );
}
